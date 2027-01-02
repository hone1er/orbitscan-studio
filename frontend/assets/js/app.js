// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * OrbitScan Studio main browser ES module entrypoint.
 * Coordinates modular UI subsystems (dom, viewport3d, model_picker, cad_cards, cad_context, rig_panel)
 * with zero build step and strict local-only CSP compatibility.
 */

import {
  escHtml,
  el,
  setText,
  clearNode,
  urlOrigin,
  cacheBustUrl,
  formatBytes,
  TOAST_TONES,
  showToast,
  modalStack,
  anyModalOpen,
  openModal,
  closeModal,
  focusableIn,
  handleModalKeydown,
  copyTextToClipboard,
  clickHiddenLink,
} from "./dom.js";

import {
  formatTriggerLabel,
  renderPipelineProgressSummary,
  shouldAutoNavigateToPipeline,
} from "./pipeline_progress.js";

import {
  loadThreeModules,
  disposeObject3D,
  MESH_SURFACE,
  createOrbit3DViewport,
  resolveRigVisualDimensions,
  transformViewDirectionBetweenSpaces,
  transformViewSyncStateBetweenSpaces,
  isViewAlignmentUsableForScan,
  invalidateViewportMeshCache,
  parseDeviationBinary,
  resolveHeatmapGhostOverlay,
  formatDeviationHover,
  buildHeatmapFixPrompt,
  formatViewerLivePillState,
  formatLedQuadState,
  formatHostResourcePill,
  cadViewAlignmentCache,
  cadViewAlignmentInflight,
  cadViewAlignmentCacheKey,
  cachedViewAlignmentFor,
  computeCadModelAlignment,
  isStaleRigSnapshot,
  resolveRigOverlayPoseOverride,
} from "./viewport3d.js";

import {
  CLOUD_PROVIDERS,
  LOCAL_PROVIDERS,
  HARNESS_PROVIDERS,
  MODEL_ALIAS_LABELS,
  MODEL_HARNESS_NAMES,
  MODEL_VENDOR_NAMES,
  MODEL_WORD_NAMES,
  MODEL_SOURCE_TAGS,
  MODEL_KEY_HINT,
  PROVIDER_MODEL_SOURCES,
  providerModelsCache,
  providerModelsSeq,
  providerModelsInflight,
  formatModelLabel,
  normalizeModelItems,
  modelChipPicks,
} from "./model_picker.js";

import {
  LOCAL_AGENT_PROVIDERS,
  CAD_AGENT_NAMES,
  CAD_HANDOFF_REASONS,
  CAD_ACTIVE_STATUSES,
  CAD_STILL_RUNNING_AFTER_S,
  CAD_RESUME_FALLBACK_PROVIDERS,
  extStatusBadgeClass,
  isCadUsageLimitPaused,
  cadHandoffReason as cadHandoffReasonCore,
  isUnstartedCadJob as isUnstartedCadJobCore,
  isCadJobLive,
  resolveJobUiState,
  resolveJobCapabilities,
  formatUsageTelemetryPill,
  buildNextActionCardSpec,
  renderCadNextActionCard,
  normalizeAutoFallbackConfig,
  filterConfiguredFallbackCandidates,
  reorderFallbackAllowlist,
  cadJobBadge as cadJobBadgeCore,
  rankResumeAlternateModels,
  resolveCadFailureGuidance,
  buildAnalysisSummaryParts,
  createResumeSwitcher,
} from "./cad_cards.js";

import { createPrinterConnectController } from "./printer_connect.js";
import {
  buildOverrideProviderOptions,
  mountAgentOverrideModelPicker,
  resolveEffectiveOverrideProvider,
} from "./agent_override_picker.js";

import {
  CAD_GOAL_HINTS,
  CAD_FEATURE_FLAG_LABELS,
  CAD_MAX_MEASUREMENTS,
  CAD_FACE_SPECS,
  CAD_DISCONNECTED_FALLBACK_POLL_MS,
  isFormDirty,
  shouldSkipPoll,
  handleCadJobUpdatedEvent,
  getCadContinuationTarget as getCadContinuationTargetCore,
  isCadJobRevisable,
  buildMissedFacePrompt,
  canOverrideCadQaGate,
  summarizePerFaceAccuracy,
} from "./cad_context.js";

import {
  STITCH_METHOD_LABELS,
  stitchSummary,
  getUsbStatusMeta,
  fetchPairedDevices,
  resolveCaptureProfileUiState,
  formatActiveVisionOptics,
  describeActiveVisionState,
  formatPhoneBatteryState,
} from "./rig_panel.js";

import {
  createDualPassFlowController,
  shouldShowFlipRecommendation,
  formatFlipPassBannerState,
} from "./dual_pass_flow.js";
import { createBenchWizardController } from "./bench_wizard.js";
import { createGuidesHubController } from "./guides_hub.js";
import { createRigCalWizardController, resolveRigCalBadgeState } from "./rig_cal_wizard.js";
import { createRigVibrationController } from "./rig_vibration_ui.js";
import {
  DEFAULT_STUDIO_PREFS,
  STUDIO_MATERIALS,
  normalizeSupportMaterial,
  normalizeStudioDefaults,
  computeAutopilotReadiness,
  shouldOpenPreflightModal,
  differsFromStudioDefaults,
  createPreflightModalController,
} from "./preflight_modal.js";
import {
  CHECKPOINT_IDS,
  normalizeCheckpoints,
  normalizePipelineOverrides,
  renderCheckpointApprovalBanner,
  resolveCheckpointSummary,
} from "./checkpoints.js";
import { renderPrescanSetupBanner } from "./prescan_setup.js";
import { createPinManager } from "./pin_manager.js";
import { createAgentChatPanel } from "./agent_chat_panel.js";
import { createStudioShell } from "./studio_shell.js";
import {
  POLY_BUDGET_PRESETS,
  normalizePolyBudget,
  describePolyBudgetImpact,
} from "./recon_poly_budget.js";

    let pinManagerRef = null;
    let agentChatRef = null;
    let studioShellRef = null;
    let lastRigCalBadgeState = null;
    let lastPipelineRunObj = null;

    function syncStudioShellState() {
      if (!studioShellRef) return;
      const printerState = printerConnectRef?.getState?.() || {};
      const activePrinterConn = printerState.activeConnection || null;
      const autoPrintArmed = Boolean(
        printerState.dispatchStatus?.auto_print_arm?.armed
        || currentSession?.auto_print_arm?.armed
      );
      studioShellRef.updateState({
        session: currentSession,
        projects: allProjects,
        rig: lastRigSnapshot,
        autoScan: lastAutoScanState,
        reconStatus: reconJobState?.status || currentSession?.reconstruction?.status || "",
        activeVision: activeVisionStatus,
        cadAgentStatus,
        cadJob: activeCadJobObj || lastDisplayedCadJob,
        extensions: extensionsList,
        selectedExtId,
        pipelines: pipelinesList,
        autoPrintArmed,
        pipelineRun: lastPipelineRunObj,
        devices: currentSession?.connected_devices || [],
        remoteZoomFactor,
        remoteZoomStops,
        remoteZoomSource,
        activePrinterId,
        printerFilaments: {
          printerName: activePrinterConn?.name || "",
          canSync: activePrinterConn?.protocol === "bambu_lan",
          filaments: Array.isArray(activePrinterConn?.synced_filaments) ? activePrinterConn.synced_filaments : [],
        },
        studioDefaults,
        rigCalBadge: lastRigCalBadgeState || { state: "uncalibrated", cls: "b-warn", text: "Calibrate Rig (30s)" },
        wsConnected: studioWsConnected,
        hardwareLease: activeHardwareLease,
        meshEditOpen,
      });
      refreshInheritedFilamentBadges();
    }

    let THREE = null, OrbitControls = null, STLLoader = null;

    async function loadThreeAsync() {
      try {
        ({ THREE, OrbitControls, STLLoader } = await loadThreeModules());
        const viewports = Object.values(VIEWPORT_BY_TAB);
        viewports.forEach(vp => vp.init());
        applyViewerGridVisibility();
        (function animate() {
          requestAnimationFrame(animate);
          // Only the viewport on the stage is drawn. Scan & Mesh can show the CAD, and AI → CAD the raw scan.
          (studioShellRef?.getActiveViewport?.() || VIEWPORT_BY_TAB[activeTab])?.render();
        })();
      } catch (e) {
        console.warn("three.js could not load; 3D preview disabled:", e);
        Object.values(VIEWPORT_BY_TAB).forEach(vp => vp.setUnavailable("3D preview unavailable"));
      }
    }

    // -----------------------------------------------------------------------
    // Global UI State & Utilities
    // -----------------------------------------------------------------------
    let activeTab = "scan";
    let currentSession = null;
    const proStatusDefault = document.getElementById("proStatusBadge").textContent;
    let projectOpenCount = 0; // goes up each time a project is opened, so late answers can be recognised
    let allProjects = []; // used only by the Projects dialog
    let projectsLoadState = "loading"; // "loading" | "ready" | "failed"
    let studioWs = null;
    let studioWsReconnectTimer = null;
    let studioWsAttempt = 0;
    let studioWsConnected = false;
    let studioWsHadConnected = false;
    let lastProjectChatSeq = 0;
    let loadedProjectChatSid = null;
    let activeHardwareLease = null;
    let meshEditOpen = false;
    let meshEditState = null;
    let meshEditShowingPreview = false;
    let autoTimer = null;
    let autoCountdownTimer = null;
    let nextAutoFireAt = 0;
    let autoScanRunning = false;
    let clearFramesAsking = false; // the "Clear all N frames?" question is showing
    let clearFramesBusy = false;
    let audioCtx = null;
    let publicConfig = null;
    let authSignedIn = false;
    let lastRigSnapshot = null;
    let lastRigCalibration = null;
    let rigCalWizardRef = null;
    let rigVibrationRef = null;
    let printerConnectRef = null;
    let lastConnectedPhone = null;
    let lastLiveMeshSeq = 0;
    let lastLiveMeshSid = null; // sequence numbers start again in every project
    let liveMeshGeneration = 0;
    let livePillStartedAtMs = 0;
    let activeScanPresetId = "cad_precision";
    const DEFAULT_SCAN_PRESETS = [
      {
        id: "draft_15s",
        label: "Fast Draft",
        description: "Quick 2-ring preview · 36 shots · reduced detail",
        detail: "reduced",
        recipe: "fast",
        dual_pass: false,
      },
      {
        id: "cad_precision",
        label: "CAD Precision",
        description: "4-ring calibrated CAD capture · 72 shots · RealityKit full detail",
        detail: "full",
        recipe: "high",
        dual_pass: false,
      },
      {
        id: "extreme_multi",
        label: "Extreme Detail",
        description: "Dense 4-ring capture · 96 shots · high-poly CAD detail",
        detail: "full",
        recipe: "ultra",
        dual_pass: false,
      },
      {
        id: "dual_flip",
        label: "Dual-Pass Flip",
        description: "Top + flipped bottom passes joined into a watertight 360° solid",
        detail: "full",
        recipe: "high",
        dual_pass: true,
      },
    ];
    let scanPresetsCatalog = DEFAULT_SCAN_PRESETS.map((p) => ({ ...p }));
    let rigEventSource = null;
    let rigSseReconnectTimer = null;
    let rigFallbackPollTimer = null;
    const seenButtonEventIds = new Set();
    let buttonListenerPrimed = false;

    // Extensions & Multi-Step Pipelines Tab state
    let extensionsList = [];
    let selectedExtId = null;
    let extJobs = [];
    let selectedExtJobId = null;
    const extReplyDrafts = new Map(); // job id -> reply text not sent yet
    let extDetailShown = { jobId: null, html: "" };
    let notificationsData = null;

    let pipelinesList = [];
    let pipelineRunsList = [];
    let activePipelineDraft = null;
    let activePipelineRunId = null;
    let activePipelineRunPoll = null;
    const autoNavigatedPipelineRunIds = new Set();
    const notifiedPipelineStatusKeys = new Set();

    // Multi-Printer & Build-Volume Fit state
    let printersCatalog = [];
    let defaultPrinterId = "bambu_h2d_h2c";
    let activePrinterId = "bambu_h2d_h2c";
    let customPrinterVol = [300, 300, 300];
    let lastMetrologyDims = null;
    let lastFitHud = null; // { text, color } shown in the 3D viewports

    // AI Mesh -> CAD Studio & Onboarding state
    let cadAgentStatus = null;
    let studioDefaults = normalizeStudioDefaults(DEFAULT_STUDIO_PREFS);
    let preflightModalRef = null;
    let selectedCadAdapter = "solidcraft";
    let activeCadJobId = null;
    let activeCadJobObj = null;
    let cadJobPollTimer = null;
    let onboardingStep = 1;
    let onboardingHwChoice = "handheld";
    let lastMeasuredCaliperMm = null;
    let reconChimeMuted = (() => { try { return localStorage.getItem("orbitscan_chime_muted") === "1"; } catch (_) { return false; } })();
    let lastNotifiedReconKey = (() => { try { return sessionStorage.getItem("orbitscan_last_notified_recon") || ""; } catch (_) { return ""; } })();

    // Network Transport & USB-C Direct Link state
    let systemNetInfo = null;
    let activeTransport = "wifi"; // "wifi" | "usb" | "mdns"
    let userPickedTransport = false;
    let systemNetRefreshInFlight = false;
    let lastPhoneConnected = false;

    // Reconstruction live progress & elapsed timer state
    const reconJobState = {
      sessionId: null,
      startedAtMs: null,
      maxProgressPct: 0,
      timer: null,
      status: "idle",
    };

    const filmstrip = document.getElementById("filmstrip");
    const reconLog = document.getElementById("reconLog");
    const progressFill = document.getElementById("progressFill");

    const triggerDownload = (url, filename = "") => clickHiddenLink(url, filename);

    async function withButtonBusy(btn, busyLabel, fn) {
      if (!btn || btn.disabled) return;
      const orig = btn.textContent;
      btn.disabled = true;
      btn.textContent = busyLabel;
      try {
        return await fn();
      } catch (err) {
        if (!(err instanceof ProjectChanged)) throw err;
      } finally {
        btn.disabled = false;
        btn.textContent = orig;
      }
    }

    /** Thrown when an answer arrives after another project was opened. Nothing needs to handle it. */
    class ProjectChanged extends Error {}
    window.addEventListener("unhandledrejection", (ev) => {
      if (ev.reason instanceof ProjectChanged) ev.preventDefault();
    });

    /** fetch() for anything that belongs to the open project: an answer for a project that was left is dropped. */
    async function projectFetch(url, opts) {
      const opened = projectOpenCount;
      const res = await fetch(url, opts);
      const body = await res.arrayBuffer();
      if (opened !== projectOpenCount) throw new ProjectChanged();
      return new Response(body.byteLength ? body : null, { status: res.status, statusText: res.statusText, headers: res.headers });
    }


    function playStudioBeep(freq = 880) {
      try {
        if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
        if (audioCtx.state === "suspended") audioCtx.resume();
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(freq, audioCtx.currentTime);
        gain.gain.setValueAtTime(0.08, audioCtx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + 0.08);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start();
        osc.stop(audioCtx.currentTime + 0.085);
      } catch (_) {}
    }

    function playButtonChime(isAbort = false) {
      playStudioBeep(isAbort ? 440 : 784);
      setTimeout(() => playStudioBeep(isAbort ? 294 : 1175), 110);
    }

    function playReconCompleteChime() {
      if (reconChimeMuted) return;
      playStudioBeep(523.25); // C5
      setTimeout(() => playStudioBeep(659.25), 115); // E5
      setTimeout(() => playStudioBeep(783.99), 230); // G5
    }

    function playReconFailedChime() {
      if (reconChimeMuted) return;
      playStudioBeep(349.23); // F4
      setTimeout(() => playStudioBeep(261.63), 160); // C4
    }

    function syncBrowserNotificationControls() {
      const supported = typeof window !== "undefined" && "Notification" in window;
      const perm = supported ? Notification.permission : "unsupported";
      const btnInline = document.getElementById("btnEnableBrowserNotif");
      const btnModal = document.getElementById("btnModalEnableBrowserNotif");
      const badgeModal = document.getElementById("notifBrowserStatus");
      if (btnInline) {
        if (!supported) {
          btnInline.textContent = "🔕 Alerts Unsupported";
          btnInline.disabled = true;
        } else if (perm === "granted") {
          btnInline.textContent = "🔔 Browser Alerts On";
          btnInline.className = "sm ghost";
          btnInline.style.borderColor = "rgba(16, 185, 129, 0.45)";
          btnInline.style.color = "#34d399";
        } else if (perm === "denied") {
          btnInline.textContent = "🔕 Blocked in Browser";
          btnInline.className = "sm ghost";
          btnInline.style.borderColor = "rgba(245, 158, 11, 0.4)";
          btnInline.style.color = "#fbbf24";
        } else {
          btnInline.textContent = "🔔 Enable Browser Alerts";
          btnInline.className = "sm primary";
          btnInline.style.borderColor = "";
          btnInline.style.color = "";
        }
      }
      if (badgeModal) {
        if (!supported) {
          badgeModal.className = "badge b-muted";
          badgeModal.textContent = "Unsupported";
        } else if (perm === "granted") {
          badgeModal.className = "badge b-pass";
          badgeModal.textContent = "Enabled ✓";
        } else if (perm === "denied") {
          badgeModal.className = "badge b-warn";
          badgeModal.textContent = "Blocked";
        } else {
          badgeModal.className = "badge b-muted";
          badgeModal.textContent = "Not Enabled";
        }
      }
      if (btnModal) {
        btnModal.disabled = !supported || perm === "granted";
        btnModal.textContent = !supported ? "N/A" : perm === "granted" ? "Enabled ✓" : perm === "denied" ? "Blocked" : "Enable";
      }
      const btnChime = document.getElementById("btnToggleReconChime");
      if (btnChime) {
        btnChime.textContent = reconChimeMuted ? "🔇 Chime Muted" : "🔊 Chime On";
      }
      const chkChime = document.getElementById("notifChimeEnabled");
      if (chkChime) chkChime.checked = !reconChimeMuted;
    }

    async function requestBrowserNotificationPermission() {
      if (typeof window === "undefined" || !("Notification" in window)) {
        showToast("Browser notifications unavailable", "Your Mac will still deliver native macOS Notification Center alerts.", "info");
        return;
      }
      if (Notification.permission === "granted") {
        showToast("Browser alerts already enabled", "You'll be notified automatically when an STL finishes or fails.", "ok");
        syncBrowserNotificationControls();
        return;
      }
      if (Notification.permission === "denied") {
        showToast("Browser notifications blocked", "Allow notifications for this site in browser settings — macOS alerts still work in the background.", "warn", 6000);
        syncBrowserNotificationControls();
        return;
      }
      try {
        const perm = await Notification.requestPermission();
        syncBrowserNotificationControls();
        if (perm === "granted") {
          showToast("Browser alerts enabled", "You'll be notified when your STL is ready even if this tab is in the background.", "ok");
        } else {
          showToast("Browser alerts not enabled", "macOS Notification Center alerts will still fire from your Mac.", "info");
        }
      } catch (_) {
        syncBrowserNotificationControls();
      }
    }

    function setReconChimeMuted(muted) {
      reconChimeMuted = Boolean(muted);
      try { localStorage.setItem("orbitscan_chime_muted", reconChimeMuted ? "1" : "0"); } catch (_) {}
      syncBrowserNotificationControls();
    }

    function fireBrowserReconNotification(kind, title, body) {
      try {
        if (typeof window === "undefined" || !("Notification" in window)) return;
        if (Notification.permission !== "granted") return;
        const n = new Notification(title, {
          body,
          tag: `orbitscan-recon-${kind}-${currentSession?.id || "active"}`,
          silent: reconChimeMuted,
        });
        n.onclick = () => {
          try { window.focus(); } catch (_) {}
          n.close();
        };
      } catch (_) {}
    }

    function notifyReconOutcome(kind, job, metrology, sid) {
      const partName = currentSession?.name || sid || "3D Part";
      const runStamp = job?.started_at ? String(Math.floor(Number(job.started_at) || 0)) : (job?.status || kind);
      const dedupeKey = `${sid || currentSession?.id || "s"}:${kind}:${runStamp}`;
      if (lastNotifiedReconKey === dedupeKey) return;
      lastNotifiedReconKey = dedupeKey;
      try { sessionStorage.setItem("orbitscan_last_notified_recon", dedupeKey); } catch (_) {}

      const doneBanner = document.getElementById("reconDoneBanner");
      if (kind === "complete") {
        const ap = currentSession?.auto_pipeline;
        const willWaitForCad = Boolean(ap?.auto_cad);
        const willWaitForNbv = Boolean(ap?.ai_nbv_infill && !job?.is_nbv_rebuild);
        const quietActive = Boolean(
          ap?.enabled && ap?.quiet_until_final && !ap?.dry_run && (willWaitForCad || willWaitForNbv)
        );
        if (quietActive) {
          return;
        }
        const dims = metrology?.dimensions_mm;
        const dimTxt = dims ? `${dims.x} × ${dims.y} × ${dims.z} mm` : "Watertight STL ready";
        const triCount = Number(metrology?.triangle_count ?? metrology?.triangles ?? metrology?.face_count ?? 0);
        const triTxt = Number.isFinite(triCount) && triCount > 0 ? ` · ${triCount.toLocaleString()} tris` : "";
        const calTxt = metrology?.calibrated ? "Calibrated mm" : "Uncalibrated — 1-click rescale ready";
        const title = `STL Ready: ${partName}`;
        const body = `${dimTxt}${triTxt} (${calTxt}). Inspect in 3D, download STL, or convert to CAD.`;
        if (doneBanner) {
          document.getElementById("reconDoneTitle").textContent = `✓ ${title}`;
          document.getElementById("reconDoneBody").textContent = body;
          doneBanner.classList.add("show");
        }
        playReconCompleteChime();
        showToast(title, body, "ok", 7000);
        fireBrowserReconNotification("complete", `OrbitScan: ${title}`, body);
      } else if (kind === "failed") {
        const errMsg = job?.error || "3D reconstruction failed — check logs or retry Balanced mode.";
        const title = `STL Build Failed: ${partName}`;
        if (doneBanner) doneBanner.classList.remove("show");
        playReconFailedChime();
        showToast(title, errMsg, "error", 7000);
        fireBrowserReconNotification("failed", `OrbitScan: ${title}`, errMsg);
      }
    }

    // Lightbox & Modals
    const imageModal = document.getElementById("imageModal");
    const filePreviewModal = document.getElementById("filePreviewModal");
    const alertsModal = document.getElementById("alertsModal");
    const connectionsModal = document.getElementById("connectionsModal");
    const onboardingModal = document.getElementById("onboardingModal");
    const mcpConfigModal = document.getElementById("mcpConfigModal");
    const printScannerModal = document.getElementById("printScannerModal");

    // Open dialogs, topmost last. Every dialog opens with openModal() and closes with closeModal().

    function openLightbox(url, title) {
      document.getElementById("modalTitle").textContent = title || "Preview";
      document.getElementById("modalImg").src = url;
      document.getElementById("modalOpenRaw").href = url;
      openModal(imageModal, closeLightbox);
    }
    function closeLightbox() {
      closeModal(imageModal);
      document.getElementById("modalImg").removeAttribute("src");
      document.getElementById("modalOpenRaw").removeAttribute("href");
    }
    document.getElementById("btnCloseModal").addEventListener("click", closeLightbox);
    imageModal.addEventListener("click", (e) => { if (e.target === imageModal) closeLightbox(); });

    // -----------------------------------------------------------------------
    // Safe In-App File Preview Modal (Strict DOM createElement/textContent only)
    // -----------------------------------------------------------------------
    const FILE_PREVIEW_MAX_TEXT_BYTES = 512 * 1024;
    const FILE_PREVIEW_IMAGE_EXTS = new Set([".png", ".jpg", ".jpeg", ".webp"]);
    const FILE_PREVIEW_TEXT_EXTS = new Set([
      ".md", ".txt", ".log", ".json", ".py", ".scad", ".sc", ".step", ".stp",
      ".csv", ".yaml", ".yml", ".xml", ".html", ".htm", ".svg", ".toml",
    ]);
    const FILE_PREVIEW_UNSAFE_RAW_EXTS = new Set([".html", ".htm", ".svg", ".xml"]);
    const filePreviewState = {
      reqId: 0,
      objectUrls: [],
      rawUrl: "",
      filename: "",
    };

    function getArtifactExtension(nameOrUrl) {
      const clean = String(nameOrUrl || "").split("#")[0].split("?")[0].trim();
      const base = clean.split("/").pop() || clean;
      const dot = base.lastIndexOf(".");
      return dot > 0 ? base.slice(dot).toLowerCase() : "";
    }

    function getArtifactDisplayName(name, url) {
      const candidate = String(name || "").trim();
      if (candidate) return candidate.split("/").pop() || candidate;
      const cleanUrl = String(url || "").split("#")[0].split("?")[0];
      try {
        return decodeURIComponent(cleanUrl.split("/").pop() || "artifact");
      } catch (_) {
        return cleanUrl.split("/").pop() || "artifact";
      }
    }

    function appendInlineParam(url) {
      const u = new URL(url, location.origin);
      u.searchParams.set("inline", "1");
      return u.pathname + u.search;
    }

    function stripInlineParam(url) {
      const u = new URL(url, location.origin);
      u.searchParams.delete("inline");
      return u.pathname + u.search;
    }

    function isSafeSameOriginArtifactUrl(url) {
      if (!url || url === "#") return false;
      try {
        const u = new URL(url, location.origin);
        return u.origin === location.origin && (u.protocol === "http:" || u.protocol === "https:");
      } catch (_) {
        return false;
      }
    }

    function revokeFilePreviewObjectUrls() {
      while (filePreviewState.objectUrls.length) {
        const objUrl = filePreviewState.objectUrls.pop();
        try { URL.revokeObjectURL(objUrl); } catch (_) {}
      }
    }

    async function downloadArtifactFile(url, filename) {
      if (!isSafeSameOriginArtifactUrl(url)) return;
      const dlUrl = stripInlineParam(url);
      const safeName = getArtifactDisplayName(filename, dlUrl);
      try {
        const res = await fetch(dlUrl, { credentials: "same-origin" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const blob = await res.blob();
        const blobUrl = URL.createObjectURL(blob);
        // Studio's own name for the file has the part's name in it.
        const sentName = /filename="([^"]+)"/.exec(res.headers.get("content-disposition") || "")?.[1];
        try {
          clickHiddenLink(blobUrl, sentName || safeName);
        } finally {
          setTimeout(() => { try { URL.revokeObjectURL(blobUrl); } catch (_) {} }, 15000);
        }
      } catch (_) {
        triggerDownload(dlUrl, safeName);
      }
    }

    function closeFilePreviewModal() {
      filePreviewState.reqId += 1;
      filePreviewState.rawUrl = "";
      filePreviewState.filename = "";
      revokeFilePreviewObjectUrls();
      document.getElementById("filePreviewToolbar")?.replaceChildren();
      document.getElementById("filePreviewBody")?.replaceChildren();
      const openRaw = document.getElementById("filePreviewOpenRaw");
      if (openRaw) {
        openRaw.removeAttribute("href");
        openRaw.hidden = true;
      }
      if (filePreviewModal) closeModal(filePreviewModal);
    }

    function setFilePreviewSizeBadge(sizeBytes) {
      const badge = document.getElementById("filePreviewSizeBadge");
      if (!badge) return;
      const num = Number(sizeBytes);
      if (Number.isFinite(num) && num > 0) {
        badge.textContent = formatBytes(num);
        badge.hidden = false;
      } else {
        badge.textContent = "";
        badge.hidden = true;
      }
    }

    function renderFilePreviewStatus(message, isError = false) {
      const body = document.getElementById("filePreviewBody");
      if (!body) return;
      const msgEl = document.createElement("div");
      msgEl.className = isError ? "file-preview-status error" : "file-preview-status";
      msgEl.textContent = message;
      body.replaceChildren(msgEl);
    }

    function previewStlInViewport(url, displayName) {
      const cleanUrl = stripInlineParam(url);
      closeFilePreviewModal();
      const isScanSessionStl = activeTab === "scan" && cleanUrl.includes("/api/sessions/");
      if (isScanSessionStl) {
        loadSTLIntoViewer(cleanUrl, true, `preview:${cleanUrl}`);
        const hud = document.getElementById("viewerDimsHud");
        if (hud) hud.textContent = `Preview: ${displayName}`;
        document.getElementById("viewportPanel")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      } else {
        if (activeTab !== "cad-agent") switchTab("cad-agent");
        loadSTLIntoCadViewer(cleanUrl, true, `preview:${cleanUrl}`);
        const hud = document.getElementById("cadViewerDimsHud");
        if (hud) hud.textContent = `Preview: ${displayName}`;
        document.getElementById("cadViewportPanel")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      showToast("Loaded 3D Mesh", `Inspecting ${displayName} in the 3D Viewport.`, "ok");
    }

    async function openFilePreviewModal({ url, name = "", sizeBytes = null } = {}) {
      if (!filePreviewModal || !isSafeSameOriginArtifactUrl(url)) return;
      const reqId = ++filePreviewState.reqId;
      revokeFilePreviewObjectUrls();

      const rawUrl = stripInlineParam(url);
      const inlineUrl = appendInlineParam(rawUrl);
      const displayName = getArtifactDisplayName(name, rawUrl);
      const ext = getArtifactExtension(displayName) || getArtifactExtension(rawUrl);
      filePreviewState.rawUrl = rawUrl;
      filePreviewState.filename = displayName;

      const titleEl = document.getElementById("filePreviewTitle");
      const typeBadge = document.getElementById("filePreviewTypeBadge");
      const openRaw = document.getElementById("filePreviewOpenRaw");
      const toolbar = document.getElementById("filePreviewToolbar");
      const body = document.getElementById("filePreviewBody");

      if (titleEl) titleEl.textContent = displayName;
      if (typeBadge) {
        typeBadge.className = "badge b-a";
        typeBadge.textContent = ext ? ext.slice(1).toUpperCase() : "FILE";
      }
      setFilePreviewSizeBadge(sizeBytes);
      toolbar?.replaceChildren();

      const rawExt = getArtifactExtension(rawUrl);
      const nameExt = getArtifactExtension(displayName);
      const hasUnsafeRawExt = FILE_PREVIEW_UNSAFE_RAW_EXTS.has(nameExt) || FILE_PREVIEW_UNSAFE_RAW_EXTS.has(rawExt);
      const canOpenRaw = !hasUnsafeRawExt && (
        FILE_PREVIEW_IMAGE_EXTS.has(ext)
        || ext === ".pdf"
        || FILE_PREVIEW_TEXT_EXTS.has(ext)
      );
      if (openRaw) {
        if (canOpenRaw) {
          openRaw.href = inlineUrl;
          openRaw.hidden = false;
        } else {
          openRaw.removeAttribute("href");
          openRaw.hidden = true;
        }
      }

      openModal(filePreviewModal, closeFilePreviewModal);

      if (ext === ".stl") {
        const box = document.createElement("div");
        box.className = "file-preview-card-box";

        const heading = document.createElement("div");
        heading.style.fontWeight = "800";
        heading.style.fontSize = "15px";
        heading.textContent = displayName;

        const desc = document.createElement("div");
        desc.style.fontSize = "12.5px";
        desc.style.color = "var(--muted)";
        desc.textContent = "3D STL mesh artifact. Load it directly into OrbitScan Studio's calibrated millimeter 3D Viewport to orbit, zoom, and measure, or download the raw file.";

        const actions = document.createElement("div");
        actions.className = "row-auto";
        actions.style.gap = "8px";
        actions.style.marginTop = "4px";

        const viewBtn = document.createElement("button");
        viewBtn.type = "button";
        viewBtn.className = "primary";
        viewBtn.textContent = "👁 View in 3D Viewport";
        viewBtn.addEventListener("click", () => previewStlInViewport(rawUrl, displayName));

        const dlBtn = document.createElement("button");
        dlBtn.type = "button";
        dlBtn.className = "emerald";
        dlBtn.textContent = "↓ Download STL";
        dlBtn.addEventListener("click", () => downloadArtifactFile(rawUrl, displayName));

        actions.appendChild(viewBtn);
        actions.appendChild(dlBtn);
        box.appendChild(heading);
        box.appendChild(desc);
        box.appendChild(actions);
        body?.replaceChildren(box);
        return;
      }

      if (FILE_PREVIEW_IMAGE_EXTS.has(ext)) {
        renderFilePreviewStatus(`Loading image ${displayName}…`);
        try {
          const res = await fetch(inlineUrl, { credentials: "same-origin" });
          if (reqId !== filePreviewState.reqId) return;
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const blob = await res.blob();
          if (reqId !== filePreviewState.reqId) return;
          setFilePreviewSizeBadge(blob.size || sizeBytes);

          const objUrl = URL.createObjectURL(blob);
          filePreviewState.objectUrls.push(objUrl);

          const stage = document.createElement("div");
          stage.className = "file-preview-img-stage";

          const img = document.createElement("img");
          img.className = "file-preview-img";
          img.alt = displayName;
          img.src = objUrl;
          stage.appendChild(img);

          const zoomGroup = document.createElement("div");
          zoomGroup.className = "seg-group";
          zoomGroup.setAttribute("role", "group");
          zoomGroup.setAttribute("aria-label", "Image zoom level");

          const infoSpan = document.createElement("span");
          infoSpan.style.fontSize = "11.5px";
          infoSpan.style.color = "var(--muted)";
          infoSpan.textContent = "Zoom: Fit";

          let currentZoom = "fit";
          const zoomBtns = [];
          const applyZoom = (mode) => {
            currentZoom = mode;
            zoomBtns.forEach(b => {
              const active = b.dataset.zoom === mode;
              b.classList.toggle("active", active);
              b.setAttribute("aria-pressed", active ? "true" : "false");
            });
            img.classList.remove("zoom-100", "zoom-200");
            if (mode === "fit") {
              img.style.width = "";
              stage.classList.remove("zoomed");
              infoSpan.textContent = img.naturalWidth ? `${img.naturalWidth} × ${img.naturalHeight} px · Fit` : "Zoom: Fit";
            } else if (mode === "100") {
              img.classList.add("zoom-100");
              img.style.width = img.naturalWidth ? `${img.naturalWidth}px` : "auto";
              stage.classList.add("zoomed");
              infoSpan.textContent = img.naturalWidth ? `${img.naturalWidth} × ${img.naturalHeight} px · 100%` : "Zoom: 100%";
            } else {
              img.classList.add("zoom-200");
              img.style.width = img.naturalWidth ? `${img.naturalWidth * 2}px` : "200%";
              stage.classList.add("zoomed");
              infoSpan.textContent = img.naturalWidth ? `${img.naturalWidth} × ${img.naturalHeight} px · 200%` : "Zoom: 200%";
            }
          };

          [
            ["fit", "Fit"],
            ["100", "100%"],
            ["200", "200%"],
          ].forEach(([mode, label]) => {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = mode === "fit" ? "sm active" : "sm";
            btn.dataset.zoom = mode;
            btn.setAttribute("aria-pressed", mode === "fit" ? "true" : "false");
            btn.textContent = label;
            btn.addEventListener("click", () => applyZoom(mode));
            zoomBtns.push(btn);
            zoomGroup.appendChild(btn);
          });

          img.addEventListener("load", () => applyZoom(currentZoom));

          toolbar?.replaceChildren(zoomGroup, infoSpan);
          body?.replaceChildren(stage);
        } catch (err) {
          if (reqId !== filePreviewState.reqId) return;
          renderFilePreviewStatus(`Could not load image preview: ${err.message}`, true);
        }
        return;
      }

      if (FILE_PREVIEW_TEXT_EXTS.has(ext)) {
        renderFilePreviewStatus(`Loading ${displayName}…`);
        try {
          const res = await fetch(inlineUrl, { credentials: "same-origin" });
          if (reqId !== filePreviewState.reqId) return;
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const buf = await res.arrayBuffer();
          if (reqId !== filePreviewState.reqId) return;
          const totalBytes = buf.byteLength;
          setFilePreviewSizeBadge(totalBytes || sizeBytes);

          const truncated = totalBytes > FILE_PREVIEW_MAX_TEXT_BYTES;
          const slice = truncated ? buf.slice(0, FILE_PREVIEW_MAX_TEXT_BYTES) : buf;
          const decoded = new TextDecoder("utf-8", { fatal: false }).decode(slice);

          const noteSpan = document.createElement("span");
          noteSpan.style.fontSize = "11.5px";
          noteSpan.style.color = "var(--muted)";
          noteSpan.textContent = FILE_PREVIEW_UNSAFE_RAW_EXTS.has(ext)
            ? "Safe plain-text view (HTML/SVG script execution disabled)"
            : (truncated ? `Showing first ${formatBytes(FILE_PREVIEW_MAX_TEXT_BYTES)} of ${formatBytes(totalBytes)}` : `${formatBytes(totalBytes)} · UTF-8 text`);

          const copyBtn = document.createElement("button");
          copyBtn.type = "button";
          copyBtn.className = "sm primary";
          copyBtn.textContent = "📋 Copy";
          copyBtn.addEventListener("click", async () => {
            try {
              await navigator.clipboard.writeText(decoded);
              showToast("Copied to Clipboard", `${displayName} text copied.`, "ok");
            } catch (_) {
              showToast("Copy Failed", "Clipboard permission denied by browser.", "warn");
            }
          });
          toolbar?.replaceChildren(noteSpan, copyBtn);

          const frag = [];
          if (truncated) {
            const banner = document.createElement("div");
            banner.className = "file-preview-note";
            banner.textContent = `Preview truncated to ${formatBytes(FILE_PREVIEW_MAX_TEXT_BYTES)} (total file size: ${formatBytes(totalBytes)}). Click ↓ Download to inspect the complete file.`;
            frag.push(banner);
          }
          const pre = document.createElement("pre");
          pre.className = "file-preview-pre";
          pre.textContent = decoded;
          frag.push(pre);
          body?.replaceChildren(...frag);
        } catch (err) {
          if (reqId !== filePreviewState.reqId) return;
          renderFilePreviewStatus(`Could not load text preview: ${err.message}`, true);
        }
        return;
      }

      if (ext === ".pdf") {
        renderFilePreviewStatus(`Loading PDF ${displayName}…`);
        try {
          const res = await fetch(inlineUrl, { credentials: "same-origin" });
          if (reqId !== filePreviewState.reqId) return;
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const buf = await res.arrayBuffer();
          if (reqId !== filePreviewState.reqId) return;
          setFilePreviewSizeBadge(buf.byteLength || sizeBytes);

          const pdfBlob = new Blob([buf], { type: "application/pdf" });
          const pdfUrl = URL.createObjectURL(pdfBlob);
          filePreviewState.objectUrls.push(pdfUrl);

          const frame = document.createElement("iframe");
          frame.className = "file-preview-pdf";
          frame.setAttribute("sandbox", "");
          frame.title = `PDF Preview: ${displayName}`;
          frame.src = pdfUrl;

          const note = document.createElement("div");
          note.style.fontSize = "11.5px";
          note.style.color = "var(--muted)";
          note.textContent = "Sandboxed PDF preview. If your browser blocks embedded PDF rendering in sandboxed frames, use Open Raw ↗ or ↓ Download above.";

          body?.replaceChildren(frame, note);
        } catch (err) {
          if (reqId !== filePreviewState.reqId) return;
          renderFilePreviewStatus(`Could not load PDF preview: ${err.message}`, true);
        }
        return;
      }

      // Generic binary artifact (e.g. .3mf, .obj, .zip)
      const box = document.createElement("div");
      box.className = "file-preview-card-box";

      const heading = document.createElement("div");
      heading.style.fontWeight = "800";
      heading.style.fontSize = "15px";
      heading.textContent = displayName;

      const desc = document.createElement("div");
      desc.style.fontSize = "12.5px";
      desc.style.color = "var(--muted)";
      desc.textContent = "Binary artifact cannot be previewed inline in the browser. Download it directly to open in your slicer or local tool.";

      const dlBtn = document.createElement("button");
      dlBtn.type = "button";
      dlBtn.className = "emerald";
      dlBtn.textContent = "↓ Download File";
      dlBtn.addEventListener("click", () => downloadArtifactFile(rawUrl, displayName));

      box.appendChild(heading);
      box.appendChild(desc);
      box.appendChild(dlBtn);
      body?.replaceChildren(box);
    }

    /** The print file an extension prepared: download button plus the settings found inside it. */
    function slicerFileCardHtml(artifacts, { needsReply = false } = {}) {
      const file = (Array.isArray(artifacts) ? artifacts : []).find(a => a?.role === "slicer_project");
      if (!file?.proxy_url || !isSafeSameOriginArtifactUrl(file.proxy_url)) return "";
      const name = file.name || "print_ready.3mf";
      const settings = (Array.isArray(file.settings) ? file.settings : []).filter(s => s?.label && s?.value);
      const opensIn = file.opens_in || "your slicer";
      const intro = file.settings_embedded
        ? `Open it in ${opensIn}. These settings are already in the file, so you can check the preview, pick the spool and print.`
        : `This file holds the part in its chosen position, but not the settings. ${settings.length ? "Enter the ones below in your slicer." : "Set them in your slicer."}`;
      return `
        <div class="slicer-file-card${file.settings_embedded ? "" : " no-settings"}">
          <div class="slicer-file-head">
            <div>
              <div class="slicer-file-title">${file.settings_embedded ? "Ready to print from your slicer" : "Oriented part for your slicer"}</div>
              <div class="slicer-file-note">${escHtml(intro)}</div>
              ${needsReply ? `<div class="slicer-file-note warn">There is still a question below. Your answer may change this file.</div>` : ""}
            </div>
            <a class="link-btn primary artifact-dl-btn" href="${escHtml(file.proxy_url)}" download="${escHtml(name)}" data-dl-url="${escHtml(file.proxy_url)}" data-dl-name="${escHtml(name)}">↓ Download print file${file.size_bytes ? ` (${escHtml(formatBytes(file.size_bytes))})` : ""}</a>
          </div>
          ${settings.length ? `<dl class="slicer-file-settings">${settings.map(s =>
            `<div><dt>${escHtml(s.label)}</dt><dd>${escHtml(s.value)}</dd></div>`).join("")}</dl>` : ""}
        </div>`;
    }

    function renderArtifactPreviewLinks(container, items) {
      if (!container) return;
      container.replaceChildren();
      const list = Array.isArray(items) ? items : [];
      list.forEach(item => {
        if (!item) return;
        const url = item.proxy_url || item.url || "";
        if (!url || url === "#" || !isSafeSameOriginArtifactUrl(url)) return;
        const name = item.name || getArtifactDisplayName("", url);
        const sizeBytes = item.size_bytes ?? item.size ?? null;

        const chip = document.createElement("span");
        chip.className = "artifact-chip";

        const previewLink = document.createElement("a");
        previewLink.className = "link-btn sm emerald artifact-preview-link";
        previewLink.href = url;
        previewLink.textContent = sizeBytes ? `👁 ${name} (${formatBytes(sizeBytes)})` : `👁 ${name}`;
        previewLink.title = `Preview ${name}`;
        previewLink.addEventListener("click", (ev) => {
          ev.preventDefault();
          openFilePreviewModal({ url, name, sizeBytes });
        });

        const dlLink = document.createElement("a");
        dlLink.className = "link-btn sm ghost artifact-dl-btn";
        dlLink.href = stripInlineParam(url);
        dlLink.download = name;
        dlLink.title = `Download ${name}`;
        dlLink.setAttribute("aria-label", `Download ${name}`);
        dlLink.textContent = "↓";
        dlLink.addEventListener("click", (ev) => {
          ev.preventDefault();
          downloadArtifactFile(url, name);
        });

        chip.appendChild(previewLink);
        chip.appendChild(dlLink);
        container.appendChild(chip);
      });
    }

    document.getElementById("btnCloseFilePreview")?.addEventListener("click", closeFilePreviewModal);
    document.getElementById("btnFilePreviewDownload")?.addEventListener("click", () => {
      if (filePreviewState.rawUrl) downloadArtifactFile(filePreviewState.rawUrl, filePreviewState.filename);
    });
    filePreviewModal?.addEventListener("click", (e) => {
      if (e.target === filePreviewModal) closeFilePreviewModal();
    });
    document.getElementById("orthoDebugLink")?.addEventListener("click", (e) => {
      const href = e.currentTarget.getAttribute("href");
      if (!href || href === "#") return;
      e.preventDefault();
      openFilePreviewModal({ url: href, name: "ortho_metrology_debug.png" });
    });

    // -----------------------------------------------------------------------
    // Top-Level Tab Switcher (1. Scan · 2. Mesh -> CAD · 3. Extensions)
    // -----------------------------------------------------------------------
    function switchTab(tab, opts = {}) {
      activeTab = tab;
      const isScan = tab === "scan";
      const isCad = tab === "cad-agent";
      const isExt = tab === "extensions";
      document.getElementById("viewScan").classList.toggle("active", isScan);
      document.getElementById("viewCadAgent").classList.toggle("active", isCad);
      document.getElementById("viewExtensions").classList.toggle("active", isExt);

      document.getElementById("tabBtnScan").classList.toggle("active", isScan);
      document.getElementById("tabBtnScan").setAttribute("aria-selected", String(isScan));
      document.getElementById("tabBtnCadAgent").classList.toggle("active", isCad);
      document.getElementById("tabBtnCadAgent").setAttribute("aria-selected", String(isCad));
      document.getElementById("tabBtnExtensions").classList.toggle("active", isExt);
      document.getElementById("tabBtnExtensions").setAttribute("aria-selected", String(isExt));

      if (isCad) {
        if (currentSession) syncCadViewportFromSession(currentSession);
        fetchCadAgentStatus().then(() => refreshModelSurface("cad"));
        if (currentSession?.id) fetchActiveVisionStatus(currentSession.id);
      } else if (isScan) {
        if (currentSession) showCurrentScan();
      } else if (isExt) {
        fetchExtensions().then(() => fetchPipelines());
        renderProjectSummaries();
      }
      if (!opts?.fromShell) {
        studioShellRef?.onExternalTabSwitch?.(tab);
      }
      if (isScan || isCad) requestAnimationFrame(() => resizeStudioViewer());
    }
    document.getElementById("tabBtnScan").addEventListener("click", () => {
      if (studioShellRef) studioShellRef.setStage(1);
      else switchTab("scan");
    });
    document.getElementById("tabBtnCadAgent").addEventListener("click", () => {
      if (studioShellRef) studioShellRef.setStage(2);
      else switchTab("cad-agent");
    });
    document.getElementById("tabBtnExtensions").addEventListener("click", () => {
      if (studioShellRef) studioShellRef.setStage(4);
      else switchTab("extensions");
    });

    const cadSummaryPlaceholder = document.getElementById("cadAnalysisSummary").innerHTML;

    /** Empty the CAD progress panel. The open project's own job, if any, is attached by fetchCadAgentStatus(). */
    function resetCadJobPanel() {
      stopCadAgentJobPoll();
      activeCadJobId = null;
      activeCadJobObj = null;
      lastDisplayedCadJob = null;
      selectedCadPreviewViewName = null;
      renderCadJobsList([]);
      const idEl = document.getElementById("cadActiveJobId");
      if (idEl) idEl.textContent = "Ready";
      const badge = document.getElementById("cadJobStatusBadge");
      if (badge) { badge.className = "badge b-muted"; badge.textContent = "Ready"; }
      renderCadStageTrack("", "");
      stopCadLiveTicker();
      renderCadActionCard(null);
      syncCadManualPromoteBar(null);
      if (typeof closeCaliperScalePopover === "function") closeCaliperScalePopover();
      if (typeof resetCadHeatmapUi === "function") resetCadHeatmapUi();
      if (typeof syncCadScaleControls === "function") syncCadScaleControls(null);
      document.getElementById("viewportRevisingBadge").style.display = "none";
      const sumEl = document.getElementById("cadAnalysisSummary");
      if (sumEl) {
        sumEl.innerHTML = cadSummaryPlaceholder;
      }
      const t3Box = document.getElementById("cadT3DetailBox");
      if (t3Box) { t3Box.style.display = "none"; t3Box.innerHTML = ""; }
      const perFaceBox = document.getElementById("cadPerFaceBox");
      if (perFaceBox) perFaceBox.style.display = "none";
      const perFaceGrid = document.getElementById("cadPerFaceGrid");
      if (perFaceGrid) perFaceGrid.replaceChildren();
      const perFaceCaption = document.getElementById("cadPerFaceCaption");
      if (perFaceCaption) { perFaceCaption.hidden = true; perFaceCaption.textContent = ""; }
      const perFaceLegend = document.getElementById("cadPerFaceLegend");
      if (perFaceLegend) perFaceLegend.textContent = "";
      const perFaceInsight = document.getElementById("cadPerFaceInsight");
      if (perFaceInsight) { perFaceInsight.hidden = true; perFaceInsight.replaceChildren(); }
      const perFaceActions = document.getElementById("cadPerFaceActions");
      if (perFaceActions) perFaceActions.hidden = true;
      const refineBtn = document.getElementById("btnRefineMissedAreas");
      if (refineBtn) refineBtn.hidden = true;
      const inspectHmBtn = document.getElementById("btnInspectHeatmapFromFaces");
      if (inspectHmBtn) inspectHmBtn.hidden = true;
      const overrideQaBtn = document.getElementById("btnOverrideQaGate");
      if (overrideQaBtn) overrideQaBtn.hidden = true;
      if (perFaceActions) perFaceActions.hidden = true;
      const replyBox = document.getElementById("cadReplyBox");
      if (replyBox) replyBox.style.display = "none";
      const compBox = document.getElementById("cadComparisonBox");
      if (compBox) compBox.style.display = "none";
      const previewImg = document.getElementById("cadComparisonPreviewImg");
      previewImg.removeAttribute("src");
      delete previewImg.dataset.shown;
      document.getElementById("cadComparisonViewTabs").innerHTML = "";
      document.getElementById("cadReplyQuestion").textContent = "";
      document.getElementById("cadReplyInput").value = "";
      const quickBox = document.getElementById("cadQuickActions");
      if (quickBox) { quickBox.style.display = "none"; quickBox.innerHTML = ""; }
      const artBox = document.getElementById("cadArtifactLinks");
      if (artBox) { artBox.style.display = "none"; artBox.innerHTML = ""; }
      const logEl = document.getElementById("cadJobLog");
      if (logEl) logEl.textContent = "Ready.";
      renderCadActionCard(null);
      if (typeof syncCadContinuationBar === "function") syncCadContinuationBar();
    }

    /** The project's CAD rebuild, or null if there is none or it failed its checks. */
    const acceptedCad = (s) => (s?.cad_rebuild?.stl_url && s.cad_rebuild.promoted !== false) ? s.cad_rebuild : null;

    /** A scan made without the mat has no real size until the user gives one dimension. */
    const needsRealSize = (s) => Boolean(
      s?.metrology && !s.metrology.calibrated && s.metrology.calibration_method !== "imported_mesh_native_units"
    );

    function showRescaleCard() {
      switchTab("scan");
      document.getElementById("uncalibratedRescaleCard").scrollIntoView({ behavior: "smooth", block: "center" });
      document.getElementById("rescaleKnownMm").focus({ preventScroll: true });
    }

    const artifactUrl = (s, name) => `/api/sessions/${encodeURIComponent(s.id)}/artifacts/${name}`;

    /** Every version of the project's model that can be printed. CAD that failed its checks is not one of them. */
    function printVersions(s) {
      const best = s.pipeline_handoff?.best_stl;
      const edited = best?.source === "mesh_edit" ? best : null;
      const cad = acceptedCad(s);
      return [
        s.metrology && { value: "scan", source: "metrology", label: "Original Scan", url: artifactUrl(s, "calibrated_part_mm.stl") },
        s.dual_pass_stitch && {
          value: "stitched", source: "dual_pass_stitch", label: "Both Sides",
          url: s.dual_pass_stitch.download_url || artifactUrl(s, "stitched_full_360_mm.stl"),
        },
        s.cad_cleanup && {
          value: "cleaned", source: "cad_cleanup", label: "Cleaned",
          url: s.cad_cleanup.download_url || artifactUrl(s, "print_ready_cad_mm.stl"),
        },
        edited && { value: "edited", source: "mesh_edit", label: "Edited", url: edited.url },
        cad && { value: "cad", source: "cad_rebuild", label: "Rebuilt CAD", url: cad.stl_url },
      ].filter(Boolean);
    }

    let printVersionPick = null; // { sid, value }: the version the user chose for the open project

    function renderPrintChoice(s) {
      const sel = document.getElementById("scanPrintVersion");
      const versions = printVersions(s);
      const has = (value) => versions.some(v => v.value === value);
      const choosing = versions.length >= 2;
      // With nothing to choose the old choice is forgotten, so it can't hide an edit made later
      if (!choosing || printVersionPick?.sid !== s.id || !has(printVersionPick.value)) printVersionPick = null;

      const key = versions.map(v => v.value).join();
      if (sel.dataset.versions !== key) { // left alone otherwise, so an open list stays open
        sel.dataset.versions = key;
        sel.replaceChildren(...versions.map(v => {
          const opt = document.createElement("option");
          opt.value = v.value;
          opt.textContent = v.label;
          return opt;
        }));
      }
      const best = versions.find(v => v.source === s.pipeline_handoff?.best_stl?.source) || versions[0];
      sel.value = printVersionPick?.value || best?.value || "";
      sel.style.display = choosing ? "" : "none";

      const hasCad = has("cad");
      document.getElementById("btnScanBarPrint").textContent = choosing ? "🖨 Print this version"
        : hasCad ? "🖨 Print the CAD model" : "🖨 Print this scan";
      document.getElementById("scanBarPrintHint").textContent = !hasCad
        ? "Keeps every detail. Best for figures and sculpted or uneven shapes."
        : choosing ? "Opens the version you choose in your slicer." : "Opens the rebuilt model in your slicer.";
    }
    document.getElementById("scanPrintVersion").addEventListener("change", (e) => {
      if (currentSession) printVersionPick = { sid: currentSession.id, value: e.target.value };
    });

    let handoffRequest = 0;
    /** An edit or a new scan changes which model is the best one; the project on screen does not know that yet. */
    async function refreshPrintChoice() {
      if (!currentSession) return;
      const request = ++handoffRequest;
      try {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/handoff`);
        if (!res.ok || request !== handoffRequest) return;
        currentSession.pipeline_handoff = await res.json();
        renderPrintChoice(currentSession);
      } catch (err) {
        if (!(err instanceof ProjectChanged)) console.warn("Could not refresh the model versions:", err);
      }
    }

    async function printCurrentModel(ev = null) {
      const s = currentSession;
      if (!s) return;
      if (needsRealSize(s)) {
        showRescaleCard();
        showToast("Set the real size first", "Measure one side of the part and enter it here, then print.", "warn");
        return;
      }
      const btn = ev?.currentTarget || null;
      const sel = document.getElementById("scanPrintVersion");
      const version = (ev && typeof ev.version === "string" && ev.version)
        ? ev.version
        : (btn?.id === "btnScanBarPrint" && sel && sel.style.display !== "none" && sel.value ? sel.value : undefined);
      const fileUrl = (version ? printVersions(s).find(v => v.value === version)?.url : s.pipeline_handoff?.best_stl?.url)
        || ev?.fallbackUrl
        || null;
      if (btn) btn.disabled = true;
      try {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(s.id)}/open-in-slicer`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ slicer: "auto", version }),
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.launched) {
          showToast(`Opened in ${data.slicer}`, "Check the orientation and supports, then slice and print.", "ok");
          return;
        }
        const stlUrl = data.stl_url || fileUrl;
        if (((res.ok || res.status === 403) && stlUrl) || (res.status === 404 && ev?.fallbackUrl)) {
          // No slicer on the Mac, or Studio is open on another device: hand over the file instead.
          triggerDownload(stlUrl);
          showToast("STL downloaded", "Open it in your slicer to print.", "ok");
          return;
        }
        showToast("Couldn't open the model", typeof data.detail === "string" ? data.detail : `HTTP ${res.status}`, "error");
      } catch (err) {
        showToast("Couldn't open the model", String(err?.message || err), "error");
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    const sendCurrentSessionToCadAgent = () => switchTab("cad-agent");
    const sendCurrentSessionToExtension = () => switchTab("extensions");

    document.getElementById("btnSendToCadMetrology").addEventListener("click", sendCurrentSessionToCadAgent);
    document.getElementById("btnSendToCadClean").addEventListener("click", sendCurrentSessionToCadAgent);
    document.getElementById("btnScanBarToCad")?.addEventListener("click", sendCurrentSessionToCadAgent);
    document.getElementById("btnScanBarPrint").addEventListener("click", printCurrentModel);
    document.getElementById("btnCadFailedPrint").addEventListener("click", printCurrentModel);
    document.getElementById("btnScanBarToExt")?.addEventListener("click", sendCurrentSessionToExtension);
    document.getElementById("btnSendToExtMetrology").addEventListener("click", sendCurrentSessionToExtension);
    document.getElementById("btnSendToExtCad").addEventListener("click", sendCurrentSessionToExtension);
    document.getElementById("btnToggleCadConnectors")?.addEventListener("click", () => {
      const dr = document.getElementById("cadConnectorsDrawer");
      if (dr) {
        dr.dataset.userToggled = "1";
        dr.open = !dr.open;
        if (dr.open) dr.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    });
    document.getElementById("btnPipeRunTop")?.addEventListener("click", () => {
      document.getElementById("btnPipeRun")?.click();
    });
    let lastMeasuredCaliperPayload = null;
    /** Offer the span measured on the scan as the reference for "Set 1 Known Dimension" & 2-Pt Caliper Popover. */
    function setRescaleCaliperSpan(mm, payload = null) {
      lastMeasuredCaliperMm = mm;
      lastMeasuredCaliperPayload = payload || null;
      document.getElementById("rescaleCaliperRow").style.display = mm == null ? "none" : "flex";
      if (mm == null) {
        document.getElementById("chkUseCaliperSpan").checked = false;
        if (typeof closeCaliperScalePopover === "function") closeCaliperScalePopover();
      } else {
        document.getElementById("rescaleCaliperLabel").textContent = `3D Caliper span: ${mm.toFixed(2)} mm`;
      }
    }

    const scanViewport = createOrbit3DViewport({
      containerId: "viewer3d", statusId: "viewerStatus", readoutId: "caliperReadout",
      measureBtnId: "btnMeasureTool", clearBtnId: "btnClearMeasure",
      snapHintId: "caliperSnapHint",
      meshColor: 0xdbeafe, emptyStatus: "No model yet",
      measureHint: "Build a calibrated STL first, then click Measure (mm).",
      onCaliperMeasured: setRescaleCaliperSpan,
      onRequestScalePopover: (payload, initialMm) => openCaliperScalePopover(payload, initialMm),
      onApplyTrueDistance: (payload, mm, btn) => applyCaliperTrueDistance(payload, mm, btn),
      onMeasureModeChange: () => studioShellRef?.syncStageCaliperButton?.(),
      onMeshLoaded: onScanModelShown,
      onUserOrbit: () => { pendingAlignmentCameraSync = null; },
      enableRigOverlay: true,
    });
    const cadViewport = createOrbit3DViewport({
      containerId: "cadViewer3d", statusId: "cadViewerStatus", readoutId: "cadCaliperReadout",
      measureBtnId: "btnCadMeasureTool", clearBtnId: "btnCadClearMeasure", emptyOverlayId: "cadViewerEmpty",
      meshColor: 0xe0f2fe, emptyStatus: "No CAD model yet",
      measureHint: "Run ✨ AI Mesh → CAD first, then click Measure (mm).",
      onCaliperMeasured: null, // CAD measurements must never feed the scan's rescale card
      onMeasureModeChange: () => studioShellRef?.syncStageCaliperButton?.(),
      onHeatmapHover: (sample) => handleCadHeatmapHover(sample),
      onHeatmapPick: (sample) => handleCadHeatmapPick(sample),
      onUserOrbit: () => { pendingAlignmentCameraSync = null; },
      enableRigOverlay: true,
      rigPlatterOnly: false,
      onMeshLoaded: () => {
        paintFitHuds();
        applyScanBlend(); // the overlay was placed over the previous model
        syncScanViewportRigOverlay(lastRigSnapshot, lastAutoScanState);
      },
    });
    const VIEWPORT_BY_TAB = { "scan": scanViewport, "cad-agent": cadViewport };

    function resizeStudioViewer() {
      Object.values(VIEWPORT_BY_TAB).forEach(vp => vp.resize()); // a hidden one ignores it
    }

    let viewerGridVisible = localStorage.getItem("orbitscan_viewer_grid_visible") !== "0";

    function applyViewerGridVisibility() {
      Object.values(VIEWPORT_BY_TAB).forEach(vp => vp.setGridVisible(viewerGridVisible));
      ["btnToggleGrid", "btnCadToggleGrid"].forEach(id => {
        const btn = document.getElementById(id);
        btn.classList.toggle("active", viewerGridVisible);
        btn.setAttribute("aria-pressed", String(viewerGridVisible));
        btn.textContent = viewerGridVisible ? "Grid: On" : "Grid: Off";
      });
    }

    ["btnToggleGrid", "btnCadToggleGrid"].forEach(id => document.getElementById(id).addEventListener("click", () => {
      viewerGridVisible = !viewerGridVisible;
      localStorage.setItem("orbitscan_viewer_grid_visible", viewerGridVisible ? "1" : "0");
      applyViewerGridVisibility();
    }));
    applyViewerGridVisibility();

    /** Put the project's scan, with its edits, in the Scan tab. */
    const showScanModel = (scan, { force = false, keepView = false, crossFadeMs = 0 } = {}) =>
      scanViewport.load(scan.url, { force, key: scan.key, keepView, crossFadeMs });

    /** Put another file of the project in the Scan tab. */
    function loadSTLIntoViewer(url) {
      const scan = scanModel(currentSession);
      if (scan && new URL(url, location.origin).pathname === new URL(scan.url, location.origin).pathname) {
        showScanModel(scan);
        return;
      }
      scanViewport.load(url, { force: true });
    }
    const loadSTLIntoCadViewer = (url, force = false, key = null, opts = {}) => cadViewport.load(url, { force, key, ...opts });

    function clearStudioMesh() {
      liveMeshGeneration += 1;
      scanViewport.clear();
      lastLiveMeshSeq = 0;
      hideViewerLivePill();
      const hud = document.getElementById("viewerDimsHud");
      if (hud) hud.textContent = "Millimeter Scale (1:1)";
    }

    function hideViewerLivePill() {
      livePillStartedAtMs = 0;
      const pill = document.getElementById("viewerLivePill");
      const toggle = document.getElementById("viewerLivePillToggle");
      if (pill) {
        pill.hidden = true;
        pill.classList.remove("expanded");
      }
      if (toggle) toggle.setAttribute("aria-expanded", "false");
    }

    function resolveSessionScaleContext(session, metrology) {
      const m = metrology || session?.metrology || null;
      const cal = lastRigCalibration || lastRigSnapshot?.rig_calibration || session?.rig_calibration || null;
      const method = String(m?.calibration_method || m?.scale_source || m?.calibration_source || "").toLowerCase();
      const metRms = m?.rms_error_mm != null ? Number(m.rms_error_mm) : NaN;
      if (m?.calibration_method === "hypermesh_already_calibrated_mm" && !m?.calibrated) {
        return { scale_source: "unverified", rms_mm: null };
      }
      if ((method === "rig_kinematics" || method === "rig_calibrated") && Number.isFinite(metRms)) {
        return { scale_source: "rig_calibrated", rms_mm: metRms };
      }
      if (m?.calibrated && (method === "handheld_known_dimension" || method === "caliper_2pt" || method === "caliper")) {
        return { scale_source: "caliper", rms_mm: null };
      }
      if (m?.calibrated && Number.isFinite(metRms)) {
        return { scale_source: "aruco", rms_mm: metRms };
      }
      const calRms = cal ? Number(cal.reprojection_rms_mm ?? cal.rms_mm) : NaN;
      if (cal && cal.valid !== false && Number.isFinite(calRms)) {
        return { scale_source: "rig_calibrated", rms_mm: calRms };
      }
      return { scale_source: "", rms_mm: null };
    }

    function renderViewerLiveLedQuad(ledMask, activeMode = false) {
      const wrap = document.getElementById("viewerLiveLedQuad");
      if (!wrap) return;
      const quadState = formatLedQuadState(ledMask, { activeMode });
      wrap.hidden = !quadState.visible;
      wrap.setAttribute("aria-label", quadState.ariaLabel);
      wrap.querySelectorAll(".led-q-dot[data-quad]").forEach((dot) => {
        const bit = Number(dot.dataset.quad) || 0;
        const on = Boolean(quadState.mask & bit);
        dot.classList.toggle("on", on);
      });
    }

    function updateViewerLivePill(payload = {}) {
      const pill = document.getElementById("viewerLivePill");
      if (!pill) return;
      if (!livePillStartedAtMs) livePillStartedAtMs = Date.now();
      const elapsedS = payload.elapsed_s != null && Number.isFinite(Number(payload.elapsed_s))
        ? Number(payload.elapsed_s)
        : Math.max(0, Math.round((Date.now() - livePillStartedAtMs) / 1000));
      const scaleCtx = payload.scale_source !== undefined
        ? { scale_source: payload.scale_source, rms_mm: payload.rms_mm ?? null }
        : resolveSessionScaleContext(currentSession, payload.metrology);
      const ledMask = payload.led_mask != null ? Number(payload.led_mask) : Number(lastRigSnapshot?.led_mask || 0);
      const photometricActive = Boolean(
        payload.photometric_active
        || activeCaptureProfile === "photometric_4led"
        || lastAutoScanState?.capture_profile === "photometric_4led"
      );
      const formatted = formatViewerLivePillState({
        stage: payload.stage || "frustums",
        elapsed_s: elapsedS,
        eta_s: payload.eta_s ?? null,
        coverage_pct: payload.coverage_pct ?? currentSession?.coverage?.overall_coverage_pct ?? null,
        frames_integrated: payload.frames_integrated ?? (currentSession?.frames?.length || null),
        scale_source: scaleCtx.scale_source,
        rms_mm: scaleCtx.rms_mm,
        is_watertight: payload.is_watertight ?? payload.metrology?.is_watertight ?? currentSession?.metrology?.is_watertight ?? null,
        led_mask: ledMask,
        photometric_active: photometricActive,
      });
      pill.hidden = false;
      const dotEl = document.getElementById("viewerLiveDot");
      const phaseEl = document.getElementById("viewerLivePhaseText");
      const timeEl = document.getElementById("viewerLiveTimeText");
      const covEl = document.getElementById("viewerLiveCoverageText");
      const scaleEl = document.getElementById("viewerLiveScaleBadge");
      if (dotEl) dotEl.className = formatted.dotCls;
      if (phaseEl) phaseEl.textContent = formatted.phaseText;
      if (timeEl) timeEl.textContent = formatted.timeText;
      if (covEl) covEl.textContent = formatted.coverageText;
      if (scaleEl) {
        scaleEl.className = `badge ${formatted.scaleBadgeCls}`;
        scaleEl.textContent = formatted.scaleBadgeText;
      }
      renderViewerLiveLedQuad(ledMask, photometricActive);
    }

    let activeSurfaceMode = "standard";
    let activeCaptureProfile = "standard_rear_1x";

    function sendCaptureProfileWs(profile) {
      if (studioWs && studioWs.readyState === WebSocket.OPEN) {
        try {
          studioWs.send(JSON.stringify({
            type: "set_capture_profile",
            profile,
            lock_ae_wb: profile === "photometric_4led",
          }));
        } catch (_) {}
      }
    }

    function syncCaptureProfileAndSurfaceUi() {
      const ui = resolveCaptureProfileUiState({
        rig: lastRigSnapshot,
        devices: currentSession?.connected_devices || (lastConnectedPhone ? [lastConnectedPhone] : []),
        surfaceMode: activeSurfaceMode,
        captureProfile: activeCaptureProfile,
        frameCount: currentSession?.frames?.length || 0,
        isRunning: autoScanRunning,
      });
      activeSurfaceMode = ui.surfaceMode;
      activeCaptureProfile = ui.captureProfile;

      const surfaceSel = document.getElementById("surfaceModeSelect");
      if (surfaceSel && surfaceSel.value !== ui.surfaceMode) {
        surfaceSel.value = ui.surfaceMode;
      }
      const profileSel = document.getElementById("captureProfileSelect");
      if (profileSel) {
        const psOpt = profileSel.querySelector('option[value="photometric_4led"]');
        if (psOpt) psOpt.disabled = !ui.ledSupported;
        if (profileSel.value !== ui.captureProfile) {
          profileSel.value = ui.captureProfile;
        }
      }
      const chk4Led = document.getElementById("chkPhotometric4Led");
      if (chk4Led) {
        chk4Led.disabled = ui.photometricDisabled;
        chk4Led.checked = ui.photometricChecked;
      }
      const wrap4Led = document.getElementById("photometric4LedWrap");
      if (wrap4Led) wrap4Led.title = ui.photometricHint;

      const ambientEl = document.getElementById("photometricAmbientPrompt");
      if (ambientEl) {
        ambientEl.textContent = ui.ambientPromptText;
        ambientEl.hidden = !ui.showAmbientPrompt;
      }
      const bannerEl = document.getElementById("smoothPartGuidanceBanner");
      if (bannerEl) {
        bannerEl.textContent = ui.smoothGuidanceText;
        bannerEl.hidden = !ui.showSmoothGuidance;
      }
    }

    document.getElementById("surfaceModeSelect")?.addEventListener("change", (ev) => {
      activeSurfaceMode = ev.target.value === "smooth_plastic" ? "smooth_plastic" : "standard";
      syncCaptureProfileAndSurfaceUi();
      onCadBriefFormChanged();
    });

    document.getElementById("captureProfileSelect")?.addEventListener("change", (ev) => {
      activeCaptureProfile = String(ev.target.value || "standard_rear_1x");
      syncCaptureProfileAndSurfaceUi();
      sendCaptureProfileWs(activeCaptureProfile);
      onCadBriefFormChanged();
    });

    document.getElementById("chkPhotometric4Led")?.addEventListener("change", (ev) => {
      if (ev.target.checked) {
        activeCaptureProfile = "photometric_4led";
      } else if (activeCaptureProfile === "photometric_4led") {
        activeCaptureProfile = "standard_rear_1x";
      }
      syncCaptureProfileAndSurfaceUi();
      sendCaptureProfileWs(activeCaptureProfile);
      onCadBriefFormChanged();
    });

    document.getElementById("viewerLivePillToggle")?.addEventListener("click", () => {
      const pill = document.getElementById("viewerLivePill");
      const toggle = document.getElementById("viewerLivePillToggle");
      if (!pill || !toggle) return;
      const next = !pill.classList.contains("expanded");
      pill.classList.toggle("expanded", next);
      toggle.setAttribute("aria-expanded", next ? "true" : "false");
    });

    function presetIdToRecipe(presetId) {
      if (presetId === "draft_15s") return "fast";
      if (presetId === "extreme_multi") return "ultra";
      return "high";
    }

    function recipeToPresetId(recipe) {
      if (recipe === "fast") return "draft_15s";
      if (recipe === "ultra" || recipe === "maximum") return "extreme_multi";
      return activeScanPresetId === "dual_flip" ? "dual_flip" : "cad_precision";
    }

    function renderScanPresetBar() {
      const group = document.getElementById("heroScanPresetGroup");
      const hintEl = document.getElementById("heroScanPresetHint");
      if (!group) return;
      const ledQuadrants = lastRigSnapshot?.capabilities?.led_quadrants === true;
      const presetMap = new Map(scanPresetsCatalog.map((p) => [p.id, p]));
      group.querySelectorAll("button[data-preset]").forEach((btn) => {
        const pid = btn.dataset.preset;
        const meta = presetMap.get(pid);
        const isActive = pid === activeScanPresetId;
        btn.classList.toggle("active", isActive);
        btn.setAttribute("aria-checked", isActive ? "true" : "false");
        const baseLabel = meta?.label || btn.textContent.replace(/\s*\+\s*4-LED$/, "");
        if (pid === "extreme_multi") {
          btn.textContent = ledQuadrants ? `${baseLabel} + 4-LED` : baseLabel;
        } else if (meta?.label) {
          btn.textContent = meta.label;
        }
      });
      if (hintEl) {
        const activeMeta = presetMap.get(activeScanPresetId);
        let desc = activeMeta?.description || "";
        if (activeScanPresetId === "extreme_multi" && ledQuadrants) {
          desc = `${desc} · 4-LED photometric lighting enabled`;
        }
        if (desc) hintEl.textContent = desc;
      }
      if (typeof studioShellRef !== "undefined") studioShellRef?.syncStage1Panel?.();
    }

    function selectScanPreset(presetId, { syncRecipe = true } = {}) {
      const validIds = new Set(scanPresetsCatalog.map((p) => p.id));
      const nextId = validIds.has(presetId) ? presetId : "cad_precision";
      activeScanPresetId = nextId;
      const meta = scanPresetsCatalog.find((p) => p.id === nextId);
      if (syncRecipe) {
        const recipeEl = document.getElementById("autoScanRecipe");
        if (recipeEl) recipeEl.value = meta?.recipe || presetIdToRecipe(nextId);
      }
      const detailEl = document.getElementById("reconDetail");
      if (detailEl && meta?.detail) {
        const hasOpt = Array.from(detailEl.options || []).some((o) => o.value === meta.detail);
        if (hasOpt) detailEl.value = meta.detail;
      }
      renderReconPolyImpact();
      renderScanPresetBar();
    }

    async function fetchReconPresets() {
      if (systemNetInfo && !systemNetInfo.recon_presets && !systemNetInfo.host_resources) {
        return;
      }
      try {
        const res = await fetch("/api/recon/presets");
        if (!res.ok) return;
        const data = await res.json();
        if (Array.isArray(data?.presets) && data.presets.length) {
          const fallbackById = new Map(DEFAULT_SCAN_PRESETS.map((p) => [p.id, p]));
          scanPresetsCatalog = data.presets.map((p) => {
            const fb = fallbackById.get(p.id) || {};
            return {
              ...fb,
              ...p,
              label: fb.label || p.label || p.id,
              detail: fb.detail || p.detail,
              recipe: fb.recipe || presetIdToRecipe(p.id),
            };
          });
          if (data.default && scanPresetsCatalog.some((p) => p.id === data.default)) {
            activeScanPresetId = data.default;
          }
          renderScanPresetBar();
        }
      } catch (_) {
        // Offline fallback catalog already initialized.
      }
    }

    (() => {
      const group = document.getElementById("heroScanPresetGroup");
      if (group) {
        group.addEventListener("click", (ev) => {
          const btn = ev.target?.closest?.("button[data-preset]");
          if (!btn) return;
          selectScanPreset(btn.dataset.preset, { syncRecipe: true });
        });
        group.addEventListener("keydown", (ev) => {
          if (ev.key !== "ArrowRight" && ev.key !== "ArrowLeft") return;
          const btns = Array.from(group.querySelectorAll("button[data-preset]"));
          if (!btns.length) return;
          const idx = Math.max(0, btns.findIndex((b) => b.dataset.preset === activeScanPresetId));
          const nextIdx = (idx + (ev.key === "ArrowRight" ? 1 : -1) + btns.length) % btns.length;
          ev.preventDefault();
          selectScanPreset(btns[nextIdx].dataset.preset, { syncRecipe: true });
          btns[nextIdx].focus();
        });
      }
      document.getElementById("autoScanRecipe")?.addEventListener("change", (ev) => {
        selectScanPreset(recipeToPresetId(ev.target.value), { syncRecipe: false });
      });
      renderScanPresetBar();
    })();

    function getCurrentRigCalContext() {
      const effRig = lastRigSnapshot || {};
      const phone = lastConnectedPhone || (currentSession?.connected_devices || []).find((d) => d.role === "single") || (currentSession?.connected_devices || [])[0] || null;
      return {
        sessionId: currentSession?.id || "",
        rigProfile: effRig.rig_profile || (Number(effRig.elevation_gear_ratio || 1) >= 2 ? "xl_450" : "compact"),
        phoneModel: phone?.device_model || phone?.model || phone?.label || phone?.name || "",
        lensZoom: phone?.zoom_factor ?? phone?.camera_zoom ?? "",
        matPreset: currentSession?.mat_preset || document.getElementById("matDownloadPreset")?.value || "standard",
        rigConnected: Boolean(effRig.connected),
        existingCalibration: lastRigCalibration || effRig.rig_calibration || currentSession?.rig_calibration || null,
      };
    }

    function updateRigCalibrationPill() {
      const btn = document.getElementById("btnOpenRigCalWizard");
      if (!btn) return;
      const ctx = getCurrentRigCalContext();
      const badge = resolveRigCalBadgeState({
        calibration: ctx.existingCalibration,
        rigProfile: ctx.rigProfile,
        phoneModel: ctx.phoneModel,
        lensZoom: ctx.lensZoom,
        matPreset: ctx.matPreset,
      });
      btn.className = `sm badge ${badge.cls} rig-cal-pill-btn`;
      btn.textContent = badge.text;
      btn.dataset.calState = badge.state;
      btn.title = badge.mismatchReasons?.length
        ? `AutoRig calibration mismatch: ${badge.mismatchReasons.join(", ")}`
        : "AutoRig Kinematic Calibration";
      lastRigCalBadgeState = badge;
      rigVibrationRef?.syncPill?.();
      syncStudioShellState();
    }

    function clearCadMesh() {
      cadViewport.clear();
      syncViewerModelToggleUI(false);
      paintFitHuds();
      document.getElementById("cadViewerDimsHud").textContent = "Parametric CAD (1:1 mm)";
    }

    const {
      parseRigid4x4, invertRigid4x4, rowMajorToColMajor, reframeCameraSameAngle,
    } = window.OrbitScanMeshEdit;

    function showCurrentScan(keepView = false) {
      const scan = scanModel(currentSession);
      if (!scan) return;
      showScanModel(scan, { keepView });
      const hud = document.getElementById("viewerDimsHud");
      if (hud) hud.textContent = scan.label;
    }

    function onScanModelShown() {
      syncScanViewportRigOverlay(lastRigSnapshot, lastAutoScanState);
    }

    let viewerModelMode = "cad"; // what the CAD viewport shows: "cad" (rebuilt CAD) | "scan" (raw scan)
    let selectedCadPreviewViewName = null;
    let pendingAlignmentCameraSync = null;

    function scanBasename(scanObj) {
      const raw = scanObj?.url;
      if (!raw || typeof raw !== "string") return "";
      try {
        const p = new URL(raw, location.origin).pathname;
        return p.split("/").pop() || "";
      } catch {
        return raw.split("?")[0].split("/").pop() || "";
      }
    }

    function applyPendingAlignmentCameraSync() {
      const p = pendingAlignmentCameraSync;
      if (!p || !currentSession || p.sessionId !== currentSession.id) return;
      const curLayer = studioShellRef?.getStageLayer?.() || "raw";
      if (curLayer !== p.toLayer) {
        pendingAlignmentCameraSync = null;
        return;
      }
      const cad = currentCadModel(currentSession);
      if (!cad || cad.key !== p.cadKey || !cad.scanToCadColMajor) return;
      const toVp = p.toLayer === "raw" ? scanViewport : cadViewport;
      const dir = p.fromLayer === "raw" ? "scan_to_cad" : "cad_to_scan";
      const nextPose = transformViewSyncStateBetweenSpaces(
        p.viewState,
        cad.scanToCadColMajor,
        { direction: dir, alignedPair: Boolean(cad.alignedPair) }
      );
      if (nextPose) {
        toVp?.syncViewPoseState?.(nextPose);
      }
      pendingAlignmentCameraSync = null;
    }

    function syncViewerModelToggleUI(hasCad, revCount = 0) {
      document.getElementById("viewerModelToggle").style.display = hasCad ? "inline-flex" : "none";
      const btnCad = document.getElementById("btnViewCadModel");
      btnCad.textContent = revCount > 0 ? `Rebuilt CAD (Rev #${revCount})` : "Rebuilt CAD";
      btnCad.classList.toggle("active", viewerModelMode !== "scan");
      document.getElementById("btnViewScanModel").classList.toggle("active", viewerModelMode === "scan");
    }

    const dimsText = (d) => `${d.x} × ${d.y} × ${d.z}`;
    const usesNativeUnits = (m) => m.calibration_method === "imported_mesh_native_units" || Boolean(m.imported_filename);

    /**
     * The project's scan mesh: the measured one, or the cleaned / stitched one if nothing is measured yet.
     */
    function scanModel(s) {
      const m = s?.metrology;
      if (m) {
        const size = dimsText(m.dimensions_mm);
        const url = `/api/sessions/${encodeURIComponent(s.id)}/artifacts/calibrated_part_mm.stl`;
        return {
          url,
          key: url,
          dims: m.dimensions_mm,
          label: m.calibrated ? `${size} mm` : usesNativeUnits(m) ? `Imported: ${size} mm` : `Unscaled: ${size} (Set 1 dim)`,
        };
      }
      const derived = [s?.cad_cleanup, s?.dual_pass_stitch].find(d => d?.download_url);
      if (!derived) return null;
      const dims = derived.dimensions_mm;
      return { url: derived.download_url, dims, label: dims ? `${dimsText(dims)} mm` : "Millimeter Scale (1:1)" };
    }

    function cadJobStlUrl(job) {
      const arts = Array.isArray(job.artifacts) ? job.artifacts : [];
      const nameOf = (a) => String(a.name || "").toLowerCase();
      return job.rebuilt_stl_url
        || (arts.find(a => nameOf(a) === "rebuilt_cad_mm.stl") || arts.find(a => nameOf(a).endsWith(".stl")))?.url;
    }

    function isCadJobBusy(job) {
      return Boolean(job.waiting_for_agent)
        || ["queued", "running", "waiting_input", "handoff_ready", "waiting_for_agent"].includes(String(job.status || "").toLowerCase());
    }

    function ensureCadViewAlignment(s, cad, scanKey, scanFileName = "") {
      if (!s?.id || !cad?.key) return;
      const exactKey = cadViewAlignmentCacheKey(s.id, cad.key, scanKey || "");
      if (cadViewAlignmentCache.has(exactKey) || cadViewAlignmentInflight.has(exactKey)) return;
      const sid = s.id;
      const jobId = cad.jobId || "";
      const qParts = [];
      if (jobId) qParts.push(`cad_job_id=${encodeURIComponent(jobId)}`);
      if (scanFileName) qParts.push(`scan_file=${encodeURIComponent(scanFileName)}`);
      const url = `/api/sessions/${encodeURIComponent(sid)}/cad-view-alignment${qParts.length ? `?${qParts.join("&")}` : ""}`;
      const req = (async () => {
        try {
          const fetcher = typeof projectFetch === "function" ? projectFetch : fetch;
          const res = await fetcher(url);
          if (!res || !res.ok) {
            cadViewAlignmentCache.set(exactKey, null);
            return;
          }
          const data = await res.json();
          const va = (data && data.available && data.view_alignment && typeof data.view_alignment === "object")
            ? data.view_alignment
            : null;
          cadViewAlignmentCache.set(exactKey, va);
          if (scanKey) cadViewAlignmentCache.set(cadViewAlignmentCacheKey(sid, cad.key, ""), va);
          if (va && currentSession?.id === sid) {
            syncCadViewportFromSession(currentSession);
            if (typeof applyPendingAlignmentCameraSync === "function") {
              applyPendingAlignmentCameraSync();
            }
            if (cadViewport.isHeatmapActive() || cadViewport.hasScanGhost()) {
              const pct = cadViewport.isHeatmapActive()
                ? Number(document.getElementById("cadScanOpacitySlider")?.value ?? 35)
                : (studioShellRef?.getScanBlend?.() ?? 0);
              const plan = scanBlendPlan(pct);
              if (plan?.enabled) {
                cadViewport.setScanGhost(plan.url, { opacity: plan.opacity, preTransform: plan.preTransform });
              } else {
                cadViewport.setScanGhost("", { opacity: 0 });
              }
            }
          }
        } catch (_) {
          // Silent on 404/network/ProjectChanged; never disrupt the 3D viewer
        } finally {
          cadViewAlignmentInflight.delete(exactKey);
        }
      })();
      cadViewAlignmentInflight.set(exactKey, req);
    }

    /**
     * The one CAD model the CAD tab shows: the job on screen, or else the project's accepted CAD.
     * Both have their own URL for the same file, so a model is identified by its job and revision.
     */
    function currentCadModel(s) {
      const cad = acceptedCad(s);
      const job = lastDisplayedCadJob?.scan_id === s.id ? lastDisplayedCadJob : null;
      const isAcceptedJob = Boolean(cad && job && cad.job_id === job.id && job.promoted !== false);
      // While a revision runs, Studio moves the job's STL away, so keep showing the accepted one
      const jobUrl = job && !isAcceptedJob && !isCadJobBusy(job) ? cadJobStlUrl(job) : null;
      const scan = typeof scanModel === "function" ? scanModel(s) : null;
      const scanKey = scan?.key || scan?.url || "";
      const scanFileName = typeof scanBasename === "function" ? scanBasename(scan) : "";
      const toModel = (url, jobId, rev, dims, note, deviationObj, outputScale = 1.0) => {
        const key = `cad:${jobId}:${rev}`;
        const dev = deviationObj && typeof deviationObj === "object" ? deviationObj : null;
        const cachedVa = typeof cachedViewAlignmentFor === "function"
          ? cachedViewAlignmentFor(s.id, key, scanKey)
          : null;
        const alignment = computeCadModelAlignment(dev, cachedVa, {
          parseRigid4x4, invertRigid4x4, rowMajorToColMajor,
        }, { scanFileName });
        const {
          scanToCadColMajor, alignedPair, keepCamera, keepAngle, needsViewAlignmentFetch,
        } = alignment;
        const scaleNum = Number(outputScale) || 1.0;
        const scaleTag = Math.abs(scaleNum - 1.0) > 1e-4 ? ` · Scale ${Math.round(scaleNum * 100)}%` : "";

        return {
          url, key, jobId, rev,
          outputScale: scaleNum,
          label: dims ? `CAD${rev > 0 ? ` Rev #${rev}` : ""}: ${dimsText(dims)} mm${scaleTag}${note}` : `Parametric CAD (1:1 mm)${scaleTag}`,
          scanToCadColMajor,
          alignedPair,
          keepCamera,
          keepAngle,
          needsViewAlignmentFetch,
        };
      };
      if (jobUrl) {
        const dev = job.deviation || (s?.cad_rebuild?.job_id === job.id ? s.cad_rebuild?.deviation : null);
        return toModel(
          jobUrl, job.id, Number(job.revision_count || 0), job.printability?.extents_mm, " · not the accepted CAD",
          dev, job.output_scale
        );
      }
      if (cad) {
        const dev = cad.deviation || (isAcceptedJob ? job?.deviation : null);
        return toModel(
          cad.stl_url, cad.job_id, Number(cad.revision_count || 0), cad.dimensions_mm, "",
          dev, cad.output_scale ?? (isAcceptedJob ? job?.output_scale : 1.0)
        );
      }
      const unpromoted = s?.cad_rebuild?.stl_url ? s.cad_rebuild : null;
      if (unpromoted && (!job || !isCadJobBusy(job))) {
        const dev = unpromoted.deviation || (job && job.id === unpromoted.job_id ? job.deviation : null);
        return toModel(
          unpromoted.stl_url, unpromoted.job_id, Number(unpromoted.revision_count || 0), unpromoted.dimensions_mm, " · not the accepted CAD",
          dev, unpromoted.output_scale ?? (job && job.id === unpromoted.job_id ? job.output_scale : 1.0)
        );
      }
      return null;
    }

    function cadViewAlignmentVersionFor(s, cad, scanKey, scanFileName = "") {
      if (!s?.id || !cad?.key) return 0;
      const cachedVa = typeof cachedViewAlignmentFor === "function"
        ? cachedViewAlignmentFor(s.id, cad.key, scanKey || "")
        : null;
      const job = lastDisplayedCadJob?.scan_id === s.id ? lastDisplayedCadJob : null;
      const dev = (job && job.id === cad.jobId ? job.deviation : null)
        || (s?.cad_rebuild?.job_id === cad.jobId ? s.cad_rebuild?.deviation : null);
      const rawDevVa = dev?.view_alignment && typeof dev.view_alignment === "object" ? dev.view_alignment : null;
      const devVa = isViewAlignmentUsableForScan(rawDevVa, scanFileName) ? rawDevVa : null;
      const validCached = isViewAlignmentUsableForScan(cachedVa, scanFileName) ? cachedVa : null;
      return Math.max(Number(validCached?.alignment_version || 0), Number(devVa?.alignment_version || 0));
    }

    function syncCadViewportFromSession(s, force = false) {
      if (!s) return;
      const cad = currentCadModel(s);
      if (!cad) {
        // A model being revised stays on screen until the new one is ready
        if (lastDisplayedCadJob?.scan_id !== s.id || !isCadJobBusy(lastDisplayedCadJob)) clearCadMesh();
        return;
      }
      syncViewerModelToggleUI(true, cad.rev);
      if (!force && activeTab !== "cad-agent" && !cadViewport.hasMesh()) return;
      const scan = scanModel(s);
      const scanKeyBase = scan?.key || scan?.url || "";
      const scanFileName = scanBasename(scan);
      if (scan && (cad.needsViewAlignmentFetch || cadViewAlignmentVersionFor(s, cad, scanKeyBase, scanFileName) < 2)) {
        ensureCadViewAlignment(s, cad, scanKeyBase, scanFileName);
      }
      const hasMesh = Boolean(cadViewport.hasFramedModel?.() ?? cadViewport.hasMesh());
      const scanToCad = cad.scanToCadColMajor || null;
      const alignedPair = Boolean(cad.alignedPair && scanToCad);
      const keepCamera = Boolean(hasMesh && (cad.keepCamera || viewerModelMode !== "scan"));
      const keepAngle = Boolean(hasMesh && cad.keepAngle);
      const activeScan = viewerModelMode === "scan" ? scan : null;
      document.getElementById("cadViewerDimsHud").textContent = (activeScan || cad).label;
      if (activeScan) {
        const scanKey = scanToCad
          ? `${scanKeyBase}|${alignedPair ? "aligned" : "rot"}:${cad.key}`
          : scanKeyBase;
        loadSTLIntoCadViewer(activeScan.url, force, scanKey, { keepCamera, keepAngle, alignedPair, preTransform: scanToCad });
      } else {
        loadSTLIntoCadViewer(cad.url, force, cad.key, { keepCamera, keepAngle, alignedPair, preTransform: null });
      }
    }

    [["btnViewCadModel", "cad"], ["btnViewScanModel", "scan"]].forEach(([id, mode]) => {
      document.getElementById(id).addEventListener("click", () => {
        viewerModelMode = mode;
        syncCadViewportFromSession(currentSession);
      });
    });

    // -----------------------------------------------------------------------
    // TAB 1: SCAN STUDIO RENDERING & HANDLERS
    // -----------------------------------------------------------------------
    function renderCoaching(coaching, sessionObj = currentSession) {
      if (!coaching) return;
      const banner = document.getElementById("coachBanner");
      const calMethod = String(sessionObj?.metrology?.calibration_method || "");
      const isImportedMesh = calMethod === "imported_mesh_native_units";
      const isUncalibratedDone = Boolean(
        sessionObj?.metrology && sessionObj.metrology.calibrated === false && !isImportedMesh
      );
      const tone = isImportedMesh ? "success" : (isUncalibratedDone ? "warn" : coaching.tone);
      banner.className = "coach-banner" + (tone === "success" ? " success" : tone === "warn" ? " warn" : "");
      document.getElementById("coachHeadline").textContent = isImportedMesh
        ? "Imported 3D Mesh Ready (Native Millimeters)"
        : isUncalibratedDone
          ? "Uncalibrated Handheld STL Ready — Set 1 Known Dimension (mm)"
          : coaching.headline;
      document.getElementById("coachHint").textContent = isImportedMesh
        ? "Imported mesh loaded in native mm units. Inspect on the 10 mm grid, send straight to AI Mesh → CAD, or use 'Set 1 Known Dimension (mm)' if your file used inches or meters."
        : isUncalibratedDone
          ? "No ArUco mat was detected. Use the 1-Click 'Set 1 Known Dimension (mm)' card above the 3D Viewport to snap exact 1:1 millimeter scale."
          : coaching.hint;
      const s = coaching.step || 1;
      [document.getElementById("step1Pill"), document.getElementById("step2Pill"), document.getElementById("step3Pill")].forEach((p, idx) => {
        const n = idx + 1;
        p.className = "step-pill" + (n < s ? " done" : n === s ? " active" : "");
      });
    }

    function formatRadarRingSummary(cov) {
      const low = Math.round(cov?.coverage_pct_low_el ?? 0);
      const midLow = Math.round(cov?.coverage_pct_mid_low_el ?? cov?.coverage_pct_mid_el ?? 0);
      const midHigh = Math.round(cov?.coverage_pct_mid_high_el ?? cov?.coverage_pct_mid_el ?? 0);
      const high = Math.round(cov?.coverage_pct_high_el ?? 0);
      return `${low}% · ${midLow}% · ${midHigh}% · ${high}%`;
    }

    function drawRadar(coverage) {
      const canvas = document.getElementById("radarCanvas");
      const ctx = canvas.getContext("2d");
      const w = canvas.width, h = canvas.height;
      const cx = w / 2, cy = h / 2;
      ctx.clearRect(0, 0, w, h);

      const bins = coverage?.bins || 12;
      const step = (Math.PI * 2) / bins;
      const ringsObj = coverage?.rings || {};
      const hasFourRings = Array.isArray(ringsObj.mid_low_el) || Array.isArray(ringsObj.mid_high_el);
      const ringLow = ringsObj.low_el || new Array(bins).fill(0);
      const ringMidLow = hasFourRings
        ? (ringsObj.mid_low_el || new Array(bins).fill(0))
        : (ringsObj.mid_el || new Array(bins).fill(0));
      const ringMidHigh = hasFourRings
        ? (ringsObj.mid_high_el || new Array(bins).fill(0))
        : new Array(bins).fill(0);
      const ringHigh = ringsObj.high_el || new Array(bins).fill(0);

      let lastHighlight = null;
      const lastSec = coverage?.last_sector || null;
      for (let i = 0; i < bins; i++) {
        const a0 = i * step - Math.PI / 2;
        const a1 = a0 + step - 0.045;

        // Ring 1 (outer): Low elevation (<22.5°, ~15°) — Cyan
        const lowCount = Number(ringLow[i] || 0);
        ctx.beginPath();
        ctx.arc(cx, cy, 116, a0, a1);
        ctx.arc(cx, cy, 96, a1, a0, true);
        ctx.closePath();
        ctx.fillStyle = lowCount > 0 ? (lowCount >= 2 ? "rgba(34, 211, 238, 0.94)" : "rgba(34, 211, 238, 0.72)") : "rgba(30, 41, 59, 0.72)";
        ctx.fill();
        if (lastSec && lastSec.ring === "low_el" && Number(lastSec.bin) === i) {
          lastHighlight = { rOut: 116, rIn: 96, a0, a1 };
        }

        // Ring 2: Mid-Low elevation (22.5°–38°, ~30°) — Amber
        const midLowCount = Number(ringMidLow[i] || 0);
        ctx.beginPath();
        ctx.arc(cx, cy, 92, a0, a1);
        ctx.arc(cx, cy, 73, a1, a0, true);
        ctx.closePath();
        ctx.fillStyle = midLowCount > 0 ? (midLowCount >= 2 ? "rgba(245, 158, 11, 0.94)" : "rgba(245, 158, 11, 0.72)") : "rgba(30, 41, 59, 0.62)";
        ctx.fill();
        if (lastSec && (lastSec.ring === "mid_low_el" || (!hasFourRings && lastSec.ring === "mid_el")) && Number(lastSec.bin) === i) {
          lastHighlight = { rOut: 92, rIn: 73, a0, a1 };
        }

        // Ring 3: Mid-High elevation (38°–54°, ~46°) — Violet
        const midHighCount = Number(ringMidHigh[i] || 0);
        ctx.beginPath();
        ctx.arc(cx, cy, 69, a0, a1);
        ctx.arc(cx, cy, 51, a1, a0, true);
        ctx.closePath();
        ctx.fillStyle = midHighCount > 0 ? (midHighCount >= 2 ? "rgba(168, 85, 247, 0.94)" : "rgba(168, 85, 247, 0.72)") : "rgba(30, 41, 59, 0.52)";
        ctx.fill();
        if (lastSec && lastSec.ring === "mid_high_el" && Number(lastSec.bin) === i) {
          lastHighlight = { rOut: 69, rIn: 51, a0, a1 };
        }

        // Ring 4 (inner): High elevation (>=54°, ~62°) — Emerald
        const highCount = Number(ringHigh[i] || 0);
        ctx.beginPath();
        ctx.arc(cx, cy, 47, a0, a1);
        ctx.arc(cx, cy, 30, a1, a0, true);
        ctx.closePath();
        ctx.fillStyle = highCount > 0 ? (highCount >= 2 ? "rgba(16, 185, 129, 0.95)" : "rgba(16, 185, 129, 0.74)") : "rgba(30, 41, 59, 0.44)";
        ctx.fill();
        if (lastSec && lastSec.ring === "high_el" && Number(lastSec.bin) === i) {
          lastHighlight = { rOut: 47, rIn: 30, a0, a1 };
        }
      }

      if (lastHighlight) {
        ctx.beginPath();
        ctx.arc(cx, cy, lastHighlight.rOut, lastHighlight.a0, lastHighlight.a1);
        ctx.arc(cx, cy, lastHighlight.rIn, lastHighlight.a1, lastHighlight.a0, true);
        ctx.closePath();
        ctx.lineWidth = 2.4;
        ctx.strokeStyle = "#f8fafc";
        ctx.stroke();
        ctx.lineWidth = 1;
      }

      ctx.beginPath();
      ctx.arc(cx, cy, 25, 0, Math.PI * 2);
      ctx.fillStyle = "#0b1322";
      ctx.fill();
      ctx.strokeStyle = "#334155";
      ctx.stroke();

      ctx.fillStyle = "#e2e8f0";
      ctx.font = "700 10.5px -apple-system, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("PART", cx, cy - 1);
      ctx.fillStyle = "#94a3b8";
      ctx.font = "8.5px -apple-system, sans-serif";
      ctx.fillText("4-Ring", cx, cy + 9);

      const overall = coverage?.overall_coverage_pct ?? coverage?.coverage_pct_any ?? 0;
      document.getElementById("coveragePct").textContent = `${Math.round(overall)}% 4-Ring`;
    }

    // --- Connect card: closed while the phone is connected, reopened when it is really gone ---
    let connectCardExpanded = true;
    let connectCardSettledOnline = false;
    let phoneOfflineSinceMs = 0;
    let connectCardTimer = null;

    /** A phone that dropped moments ago still counts, so nothing switches or resets while it reconnects. */
    function phoneOnlineOrReconnecting() {
      return Boolean(lastPhoneConnected || connectCardSettledOnline);
    }

    function applyConnectCard() {
      const details = document.getElementById("phoneConnectDetails");
      const btn = document.getElementById("btnTogglePhoneConnect");
      details.hidden = !connectCardExpanded;
      document.getElementById("lanUrlHint").hidden = !connectCardExpanded;
      btn.setAttribute("aria-expanded", String(connectCardExpanded));
      btn.textContent = connectCardExpanded ? "Hide QR code" : "Show QR code";
    }

    function updateConnectCard() {
      clearTimeout(connectCardTimer);
      if (lastPhoneConnected) phoneOfflineSinceMs = 0;
      else if (!phoneOfflineSinceMs) phoneOfflineSinceMs = Date.now();
      const offlineMs = phoneOfflineSinceMs ? Date.now() - phoneOfflineSinceMs : 0;
      const wasOnline = connectCardSettledOnline;
      const next = phoneConnectLogic.decideConnectCard({
        expanded: connectCardExpanded, wasOnline, online: lastPhoneConnected, offlineMs,
      });
      connectCardExpanded = next.expanded;
      connectCardSettledOnline = next.settledOnline;
      if (next.reconnecting) {
        document.getElementById("statusPhone").textContent = "Reconnecting to your iPhone…";
        connectCardTimer = setTimeout(() => updateConnectCard(), 500);
      } else if (wasOnline && !next.settledOnline) {
        document.getElementById("statusPhone").textContent = "iPhone disconnected. Open the OrbitScan app to reconnect, or scan the QR code.";
        // The QR code is only visible again from now, so the "taking too long?" help starts counting now.
        if (activeTransport === "wifi" || activeTransport === "mdns") markWifiQrShown();
        refreshSystemNetworkInfo();
      }
      applyConnectCard();
    }
    document.getElementById("btnTogglePhoneConnect").addEventListener("click", () => {
      connectCardExpanded = !connectCardExpanded;
      applyConnectCard();
    });

    // --- Live view: newest preview frame only; a slow browser skips frames instead of falling behind ---
    let liveViewOn = false;
    let phoneSupportsLiveView = false;
    let liveFrameDecoding = false;
    let lastLiveFrameAtMs = 0;

    function renderLiveViewNote() {
      const note = document.getElementById("liveViewNote");
      const fresh = Date.now() - lastLiveFrameAtMs < 3000;
      note.hidden = fresh;
      document.getElementById("liveViewCanvas").style.opacity = fresh ? "1" : "0.25";
      if (!fresh) note.textContent = phoneSupportsLiveView ? "Waiting for the camera…" : "Waiting for your iPhone to reconnect…";
      document.getElementById("studioLiveFrame")?.classList.toggle("has-stream", fresh);
      if (rigCalWizardRef) rigCalWizardRef.syncLive();
    }

    function renderLiveView() {
      const btn = document.getElementById("btnLiveView");
      const panel = document.getElementById("liveViewPanel");
      btn.hidden = !phoneSupportsLiveView && !liveViewOn;
      btn.setAttribute("aria-pressed", String(liveViewOn));
      btn.textContent = `Live View: ${liveViewOn ? "On" : "Off"}`;
      panel.hidden = !liveViewOn;
      if (liveViewOn) renderLiveViewNote();
      else {
        lastLiveFrameAtMs = 0;
        document.getElementById("studioLiveFrame")?.classList.remove("has-stream");
        const note = document.getElementById("liveViewNote");
        note.hidden = false;
        note.textContent = lastPhoneConnected
          ? (phoneSupportsLiveView ? "Live view is off." : "This iPhone app has no live view. Update it to see the camera here.")
          : "Pair your iPhone to see its camera here.";
        if (rigCalWizardRef) rigCalWizardRef.syncLive();
      }
    }
    setInterval(() => { if (liveViewOn) renderLiveViewNote(); }, 1000);

    async function drawLiveFrame(blob, sock) {
      if (!liveViewOn || liveFrameDecoding || document.hidden) return;
      liveFrameDecoding = true;
      try {
        const bmp = await createImageBitmap(blob);
        if (studioWs === sock && liveViewOn) {
          const canvas = document.getElementById("liveViewCanvas");
          if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
            canvas.width = bmp.width;
            canvas.height = bmp.height;
          }
          canvas.getContext("2d").drawImage(bmp, 0, 0);
          if (rigCalWizardRef) rigCalWizardRef.drawLiveFrame(bmp);
          lastLiveFrameAtMs = Date.now();
          renderLiveViewNote();
        }
        bmp.close();
      } catch (_) {
        // A damaged preview frame is skipped; the next one replaces it.
      } finally {
        liveFrameDecoding = false;
      }
    }
    document.getElementById("btnLiveView").addEventListener("click", () => {
      sendStudioCommand({ type: "set_live_view", enabled: !liveViewOn }, "Live View");
    });

    /** Send a command over the project's connection. Returns false, and says so, while it is down. */
    function sendStudioCommand(msg, label) {
      if (studioWs && studioWs.readyState === WebSocket.OPEN) {
        studioWs.send(JSON.stringify(msg));
        return true;
      }
      showToast("Studio is reconnecting", `Try ${label} again in a moment.`, "warn");
      return false;
    }

    // --- iPhone light and zoom, set from here. The phone reports what it really did; for a phone
    // that reports nothing, the last thing asked for is shown. ---
    const DEFAULT_ZOOM_STOPS = [1, 1.5, 2, 4];
    let remoteTorchOn = false;
    let remoteTorchAvailable = false;
    let remoteZoomFactor = null;
    let remoteZoomStops = [];
    let remoteZoomSource = "manual";
    let remoteTorchReported = false;
    let remoteZoomReported = false;
    let remoteFocusSupported = false;
    let remoteFocusLocked = false;
    let remoteFocusBusy = false;
    let remoteFocusPosition = null;
    let remoteFocusSource = "auto";
    let remoteFocusDragging = false;
    let remoteFocusBusyTimer = null;
    let liveViewFocusRingTimer = null;

    function syncRemoteCamera(phone) {
      remoteTorchAvailable = Boolean(phone) && phone.torch_available !== false;
      remoteTorchReported = typeof phone?.torch_enabled === "boolean";
      remoteZoomReported = Number.isFinite(phone?.zoom_factor);
      if (!phone || remoteTorchReported) remoteTorchOn = Boolean(phone?.torch_enabled);
      if (!phone || remoteZoomReported) remoteZoomFactor = phone?.zoom_factor ?? null;
      const stops = Array.isArray(phone?.zoom_stops) ? phone.zoom_stops : DEFAULT_ZOOM_STOPS;
      remoteZoomStops = phone ? [...new Set(stops.filter(z => Number.isFinite(z) && z > 0))].sort((a, b) => a - b) : [];

      if (!phone) {
        remoteFocusSupported = false;
        remoteFocusLocked = false;
        remoteFocusBusy = false;
        remoteFocusPosition = null;
        remoteFocusSource = "auto";
        clearTimeout(remoteFocusBusyTimer);
        remoteFocusBusyTimer = null;
      } else {
        remoteFocusSupported = phone.focus_supported !== false;
        if (typeof phone.focus_busy === "boolean") {
          remoteFocusBusy = phone.focus_busy;
          if (!remoteFocusBusy && remoteFocusBusyTimer) {
            clearTimeout(remoteFocusBusyTimer);
            remoteFocusBusyTimer = null;
          }
        }
        if (typeof phone.focus_source === "string" && ["auto", "platter", "point", "manual"].includes(phone.focus_source)) {
          remoteFocusSource = phone.focus_source;
        }
        if (phone.focus_position === "auto") {
          remoteFocusPosition = null;
          remoteFocusLocked = false;
        } else if (Number.isFinite(phone.focus_position)) {
          remoteFocusPosition = Number(phone.focus_position);
          remoteFocusLocked = typeof phone.focus_locked === "boolean" ? phone.focus_locked : true;
        } else if (typeof phone.focus_locked === "boolean") {
          remoteFocusLocked = phone.focus_locked;
        }
      }
      renderRemoteCamera();
    }

    function renderRemoteCamera() {
      const btnTorch = document.getElementById("btnRemoteTorch");
      btnTorch.hidden = !remoteTorchAvailable;
      btnTorch.setAttribute("aria-pressed", String(remoteTorchOn));
      btnTorch.textContent = `🔦 Light: ${remoteTorchOn ? "On" : "Off"}`;

      const formatZoomNum = (rawZ) => {
        const n = Number(rawZ);
        if (!Number.isFinite(n) || n <= 0) return "";
        const rounded = Math.round(n * 100) / 100;
        const hundredths = Math.round(rounded * 100) % 10;
        return `${hundredths !== 0 ? rounded.toFixed(2) : rounded.toFixed(1)}×`;
      };
      const group = document.getElementById("remoteZoomGroup");
      group.hidden = remoteZoomStops.length <= 1;
      // Phones report often: keep the same buttons, so keyboard focus and a click in progress survive
      const key = remoteZoomStops.join();
      if (group.dataset.stops !== key) {
        group.dataset.stops = key;
        group.replaceChildren(...remoteZoomStops.map(zoom => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.dataset.zoom = String(zoom);
          btn.textContent = `${Number(zoom.toFixed(1))}×`;
          btn.addEventListener("click", () => {
            if (!sendStudioCommand({ type: "set_zoom", zoom }, "the zoom")) return;
            remoteZoomSource = "manual";
            if (!remoteZoomReported) {
              remoteZoomFactor = zoom;
              renderRemoteCamera();
              syncStudioShellState();
            }
          });
          return btn;
        }));
      }
      const matchedStop = remoteZoomFactor !== null && remoteZoomStops.length
        ? remoteZoomStops.find((zoom) => Math.abs(zoom - remoteZoomFactor) <= 0.03) ?? null
        : null;
      for (const btn of group.querySelectorAll("button[data-zoom]")) {
        btn.setAttribute("aria-pressed", String(matchedStop !== null && Math.abs(Number(btn.dataset.zoom) - matchedStop) <= 0.03));
      }
      const existingCustomBadge = group.querySelector(".remote-zoom-custom-badge");
      if (remoteZoomFactor !== null && matchedStop === null) {
        const isAi = String(remoteZoomSource || "").startsWith("ai_");
        const badgeText = `${isAi ? "AI " : ""}${formatZoomNum(remoteZoomFactor)}`;
        if (existingCustomBadge) {
          existingCustomBadge.textContent = badgeText;
        } else {
          const badge = document.createElement("span");
          badge.className = "remote-zoom-custom-badge";
          badge.setAttribute("data-testid", "remote-zoom-live-readout");
          badge.textContent = badgeText;
          group.appendChild(badge);
        }
      } else if (existingCustomBadge) {
        existingCustomBadge.remove();
      }

      const focusLabel = remoteFocusBusy
        ? "Focusing…"
        : (remoteFocusLocked && Number.isFinite(remoteFocusPosition)
          ? `${remoteFocusPosition.toFixed(2)} 🔒`
          : (remoteFocusLocked ? "Locked 🔒" : "Auto"));

      const btnFocus = document.getElementById("btnRemoteFocusPlatter");
      btnFocus.hidden = !remoteFocusSupported;
      btnFocus.disabled = remoteFocusBusy;
      btnFocus.setAttribute("aria-pressed", String(remoteFocusLocked));
      btnFocus.textContent = remoteFocusBusy
        ? "🎯 Focusing…"
        : (remoteFocusLocked && Number.isFinite(remoteFocusPosition)
          ? `🎯 Focus: ${remoteFocusPosition.toFixed(2)} 🔒`
          : (remoteFocusLocked ? "🎯 Focus Locked 🔒" : "🎯 Focus Platter"));

      const btnFocusAuto = document.getElementById("btnRemoteFocusAuto");
      btnFocusAuto.hidden = !(remoteFocusSupported && remoteFocusLocked && !remoteFocusBusy);

      const focusBar = document.getElementById("liveViewFocusBar");
      focusBar.hidden = !remoteFocusSupported;

      const focusVal = document.getElementById("remoteFocusValue");
      focusVal.textContent = focusLabel;

      const focusSlider = document.getElementById("remoteFocusSlider");
      if (Number.isFinite(remoteFocusPosition) && !remoteFocusDragging) {
        focusSlider.value = remoteFocusPosition.toFixed(2);
      }
      const btnLivePlatter = document.getElementById("btnLiveFocusPlatter");
      btnLivePlatter.disabled = remoteFocusBusy;
      const btnLiveAuto = document.getElementById("btnLiveFocusAuto");
      btnLiveAuto.disabled = remoteFocusBusy || !remoteFocusLocked;
      syncStudioShellState();
    }

    document.getElementById("btnRemoteTorch").addEventListener("click", () => {
      const enabled = !remoteTorchOn;
      if (!sendStudioCommand({ type: "set_torch", enabled }, "the light")) return;
      if (!remoteTorchReported) {
        remoteTorchOn = enabled;
        renderRemoteCamera();
      }
    });

    function requestPlatterFocus() {
      if (!sendStudioCommand({ type: "set_focus", focus_position: "platter" }, "platter focus")) return;
      remoteFocusBusy = true;
      renderRemoteCamera();
      clearTimeout(remoteFocusBusyTimer);
      remoteFocusBusyTimer = setTimeout(() => {
        remoteFocusBusyTimer = null;
        if (remoteFocusBusy) {
          remoteFocusBusy = false;
          renderRemoteCamera();
        }
      }, 6000);
    }

    function requestAutoFocus() {
      if (!sendStudioCommand({ type: "set_focus", focus_position: "auto" }, "autofocus")) return;
      clearTimeout(remoteFocusBusyTimer);
      remoteFocusBusyTimer = null;
      remoteFocusBusy = false;
      remoteFocusLocked = false;
      remoteFocusPosition = null;
      remoteFocusSource = "auto";
      renderRemoteCamera();
    }

    document.getElementById("btnRemoteFocusPlatter").addEventListener("click", requestPlatterFocus);
    document.getElementById("btnRemoteFocusAuto").addEventListener("click", requestAutoFocus);
    document.getElementById("btnLiveFocusPlatter").addEventListener("click", requestPlatterFocus);
    document.getElementById("btnLiveFocusAuto").addEventListener("click", requestAutoFocus);

    const _remoteFocusSlider = document.getElementById("remoteFocusSlider");
    _remoteFocusSlider.addEventListener("pointerdown", () => { remoteFocusDragging = true; });
    _remoteFocusSlider.addEventListener("pointerup", () => { remoteFocusDragging = false; });
    _remoteFocusSlider.addEventListener("pointercancel", () => { remoteFocusDragging = false; });
    _remoteFocusSlider.addEventListener("input", () => {
      const v = Number(_remoteFocusSlider.value);
      if (Number.isFinite(v)) {
        document.getElementById("remoteFocusValue").textContent = `${v.toFixed(2)} (drag)`;
      }
    });
    _remoteFocusSlider.addEventListener("change", () => {
      remoteFocusDragging = false;
      const v = Number(_remoteFocusSlider.value);
      if (!Number.isFinite(v) || v < 0 || v > 1) return;
      if (!sendStudioCommand({ type: "set_focus", focus_position: Number(v.toFixed(2)) }, "manual focus")) return;
      remoteFocusPosition = Number(v.toFixed(2));
      remoteFocusLocked = true;
      remoteFocusSource = "manual";
      renderRemoteCamera();
    });

    document.getElementById("liveViewCanvas").addEventListener("click", (ev) => {
      if (!liveViewOn || !remoteFocusSupported) return;
      const canvas = ev.currentTarget;
      const rect = canvas.getBoundingClientRect();
      if (!(rect.width > 0 && rect.height > 0)) return;
      const x = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
      const y = Math.max(0, Math.min(1, (ev.clientY - rect.top) / rect.height));
      if (!sendStudioCommand({
        type: "set_focus",
        focus_position: "point",
        x: Number(x.toFixed(4)),
        y: Number(y.toFixed(4)),
      }, "tap-to-focus")) return;
      const ring = document.getElementById("liveViewFocusRing");
      ring.style.left = `${(x * 100).toFixed(2)}%`;
      ring.style.top = `${(y * 100).toFixed(2)}%`;
      ring.hidden = false;
      clearTimeout(liveViewFocusRingTimer);
      liveViewFocusRingTimer = setTimeout(() => { ring.hidden = true; }, 1200);
    });

    function renderDevices(devices, { liveView = false } = {}) {
      if (currentSession) currentSession.connected_devices = Array.isArray(devices) ? devices : [];
      const phone = devices.find(d => d.role === "single") || devices[0] || null;
      lastConnectedPhone = phone;
      lastPhoneConnected = Boolean(phone);
      updateRigCalibrationPill();
      syncCaptureProfileAndSurfaceUi();
      const elStatus = document.getElementById("statusPhone");
      const cue = document.getElementById("phoneReadinessCue");
      const obPhone = document.getElementById("onboardPhoneStatus");
      const navBatt = document.getElementById("navPhoneBatteryPill");
      const sideBatt = document.getElementById("phoneBatteryBadge");
      const batt = formatPhoneBatteryState(phone);
      if (navBatt) {
        navBatt.hidden = !batt.visible;
        navBatt.className = batt.navClass;
        navBatt.textContent = batt.navText;
        navBatt.title = batt.title || "Connected iPhone battery level";
      }
      if (sideBatt) {
        sideBatt.hidden = !batt.visible;
        sideBatt.className = `badge ${batt.badgeClass}`;
        sideBatt.textContent = batt.shortText;
        sideBatt.title = batt.title || "Connected iPhone battery level";
      }
      if (phone) {
        elStatus.className = "status-line online";
        hideWifiHangHelp();
        usbAutoSwitchBanner = null;
        renderUsbAutoNotice();
        const waiting = phone.pending_uploads || 0;
        elStatus.textContent = `● Connected · ${phone.resolution || "48MP Ready"} · ${phone.rtt_ms ?? "--"}ms`
          + (batt.visible ? ` · ${batt.shortText}` : "")
          + (waiting ? ` · ${waiting} photo${waiting === 1 ? "" : "s"} still sending` : "");
        cue.className = "badge b-pass";
        cue.textContent = "Phone Connected ✓";
        if (obPhone) { obPhone.className = "badge b-pass"; obPhone.textContent = `iPhone Connected ✓ (${phone.resolution || "48MP"})`; }
      } else {
        elStatus.className = "status-line";
        elStatus.textContent = "Scan QR with your iPhone…";
        if (systemNetInfo?.usb_ip) {
          cue.className = "badge b-pass";
          cue.textContent = "USB-C Instant Link ✓";
        } else if (systemNetInfo?.lan_ip && systemNetInfo.lan_ip !== "127.0.0.1") {
          cue.className = "badge b-a";
          cue.textContent = "Wi-Fi Ready";
        } else {
          cue.className = "badge b-muted";
          cue.textContent = "Standby";
        }
        if (obPhone) { obPhone.className = "badge b-muted"; obPhone.textContent = "Waiting for iPhone…"; }
      }
      updateConnectCard();
      liveViewOn = Boolean(liveView);
      phoneSupportsLiveView = Boolean(phone?.supports_live_view);
      renderLiveView();
      syncRemoteCamera(phone);
      syncStudioShellState();
    }

    function getSelectedMultiColor3mfSpec() {
      const matPreset = document.getElementById("matDownloadPreset")?.value || "standard";
      if (matPreset === "xl_450") {
        const plate = Number(document.getElementById("matMultiColorPlate")?.value || 1) || 1;
        return { preset: "xl_platter", plate };
      }
      if (matPreset === "macro") {
        return { preset: "macro", plate: 1 };
      }
      const target = document.getElementById("matMultiColorTarget")?.value || "compact_platter";
      return { preset: target, plate: 1 };
    }

    function syncMultiColorMatControls() {
      const matPreset = document.getElementById("matDownloadPreset")?.value || "standard";
      const targetSel = document.getElementById("matMultiColorTarget");
      const plateSel = document.getElementById("matMultiColorPlate");
      const mcDl = document.getElementById("dlMat3mf");
      const mcZip = document.getElementById("dlMat3mfZip");
      const mcHint = document.getElementById("matMultiColorHint");

      if (targetSel) targetSel.style.display = matPreset === "standard" ? "block" : "none";
      if (plateSel) plateSel.style.display = matPreset === "xl_450" ? "block" : "none";
      if (mcZip) mcZip.style.display = matPreset === "xl_450" ? "inline-flex" : "none";

      const spec = getSelectedMultiColor3mfSpec();
      const qs = spec.preset === "xl_platter"
        ? `preset=xl_platter&plate=${encodeURIComponent(spec.plate)}`
        : `preset=${encodeURIComponent(spec.preset)}`;
      if (mcDl) {
        mcDl.href = `/api/calibration-mat/3mf?${qs}`;
        mcDl.textContent = spec.preset === "xl_platter"
          ? `Wedge ${spec.plate} .3mf`
          : "Multi-Color .3mf";
      }
      if (mcHint) {
        if (spec.preset === "xl_platter") {
          mcHint.innerHTML = `Built into the 8 interlocking Ø520 mm XL platter wedges (1 wedge/plate, prints <b>top-face-down</b>, zero supports, 3 swaps at bottom 0.6 mm). Opens in Bambu Studio with Slot 1: <b>Matte White PLA</b> + Slot 2: <b>Matte Black PLA</b> pre-assigned. Pin Wedges 1→8 clockwise using the 1–8 inner-hub dots.`;
        } else if (spec.preset === "compact_platter" || spec.preset === "lazy_susan_platter") {
          const name = spec.preset === "compact_platter" ? "Compact 202×202 mm platter" : "Lazy Susan 202×202 mm platter";
          mcHint.innerHTML = `Built directly into the <b>${name}</b> (prints <b>top-face-down</b>, zero supports, 3 swaps at bottom 0.6 mm). Opens in Bambu Studio with Slot 1: <b>Matte White PLA</b> + Slot 2: <b>Matte Black PLA</b> pre-assigned.`;
        } else {
          const dimLbl = spec.preset === "macro" ? "112×112×2.0 mm" : "184×184×2.0 mm";
          mcHint.innerHTML = `Prints <b>face-down</b> (${dimLbl} drop-in plate, 0.6 mm flush inlay, 3 swaps). Opens in Bambu Studio with Slot 1: <b>Matte White PLA</b> + Slot 2: <b>Matte Black PLA</b> pre-assigned. Flip face-up onto any single-color platter or desk.`;
        }
      }
    }

    function openMultiColorMatInSlicer(preset, plate, btnEl) {
      const plateNum = Number(plate || 1);
      return openInSlicer({
        url: "/api/calibration-mat/open-in-slicer",
        body: { preset, plate: plateNum },
        fallbackDownloadUrl: `/api/calibration-mat/3mf?preset=${encodeURIComponent(preset)}&plate=${encodeURIComponent(plateNum)}`,
        btnEl,
      });
    }

    function syncMatDownloadLinks(preset) {
      const p = (preset === "xl_450" || preset === "macro") ? preset : "standard";
      const sel = document.getElementById("matDownloadPreset");
      if (sel && sel.value !== p) sel.value = p;
      const letterEl = document.getElementById("dlMatLetter");
      const a4El = document.getElementById("dlMatA4");
      const posterEl = document.getElementById("dlMatPoster");
      const hintEl = document.getElementById("matDownloadHint");
      const mcBox = document.getElementById("matMultiColorBox");

      letterEl.href = `/api/calibration-mat?preset=${encodeURIComponent(p)}&paper=letter`;
      a4El.href = `/api/calibration-mat?preset=${encodeURIComponent(p)}&paper=a4`;
      if (mcBox) mcBox.style.display = "flex";
      if (p === "xl_450") {
        letterEl.textContent = "3×3 Tiled Letter PDF";
        a4El.textContent = "3×3 Tiled A4 PDF";
        posterEl.href = `/api/calibration-mat?preset=xl_450&paper=poster`;
        posterEl.style.display = "inline-flex";
        hintEl.innerHTML = "<b>Paper XL Mat Option:</b> Print all 9 Letter/A4 tiles at <b>100% Actual Size</b> (12 mm overlap crosshairs + Page 10 guide) or the 540×540 mm poster for single-color XL platters.";
      } else {
        letterEl.textContent = "PDF (Letter)";
        a4El.textContent = "PDF (A4)";
        posterEl.style.display = "none";
        hintEl.innerHTML = "<b>Paper PDF Option:</b> Print at <b>100% Actual Size</b> on matte paper for single-color platters. Measure the bottom caliper bar to eliminate printer stretch.";
      }
      syncMultiColorMatControls();
    }
    document.getElementById("matDownloadPreset").addEventListener("change", (e) => syncMatDownloadLinks(e.target.value));
    document.getElementById("matMultiColorTarget")?.addEventListener("change", () => syncMultiColorMatControls());
    document.getElementById("matMultiColorPlate")?.addEventListener("change", () => syncMultiColorMatControls());
    document.querySelectorAll(".sidebar details.drawer").forEach((drawer) => {
      drawer.addEventListener("toggle", () => {
        if (drawer.open) {
          requestAnimationFrame(() => drawer.scrollIntoView({ behavior: "smooth", block: "nearest" }));
        }
      });
    });
    document.getElementById("btnOpenMat3mfSlicer")?.addEventListener("click", (e) => {
      const spec = getSelectedMultiColor3mfSpec();
      return openMultiColorMatInSlicer(spec.preset, spec.plate, e.currentTarget);
    });

    function syncScanCardHeadings(isUncalibratedHandheld) {
      const buildTitle = document.getElementById("buildCardTitle");
      const vpTitle = document.getElementById("viewportCardTitle");
      if (buildTitle) {
        buildTitle.textContent = isUncalibratedHandheld
          ? "3. Build 3D STL Mesh"
          : "3. Build Calibrated Millimeter STL";
      }
      if (vpTitle) {
        vpTitle.textContent = isUncalibratedHandheld
          ? "3D Mesh Viewport (Scale Pending)"
          : "Calibrated 3D Mesh Viewport (1 Grid = 10 mm)";
      }
    }

    function renderSession(s, { switchedSession = false } = {}) {
      if (switchedSession) {
        viewerModelMode = "cad";
        lastFitHud = null;
        clearStudioMesh();
        clearCadMesh();
        reconLog.textContent = "Ready. Capture 24–60 crisp views on the calibration mat, then click Build.";
        progressFill.style.width = "0%";
        resetReconMonitor();
      }
      currentSession = s;
      if (switchedSession) {
        lastAutoOpenedPrescanKey = null;
        remoteZoomSource = "manual";
        lastProjectChatSeq = 0;
        loadedProjectChatSid = null;
        activeHardwareLease = null;
        meshEditOpen = false;
        meshEditState = null;
        meshEditShowingPreview = false;
        studioWsHadConnected = false;
        hideMeshEditPreviewNotice();
      }
      pinManagerRef?.setSession(s.id);
      agentChatRef?.setSession(s.id);
      if (s.id && (switchedSession || loadedProjectChatSid !== s.id)) {
        loadedProjectChatSid = s.id;
        void fetchProjectChatEvents(s.id, { afterSeq: 0, limit: 300 });
      }
      if (switchedSession) {
        void printerConnectRef?.refreshDispatchStatus?.();
      }
      if (s.id !== lastLiveMeshSid) { lastLiveMeshSid = s.id; lastLiveMeshSeq = 0; }

      document.getElementById("activeSessionTitle").textContent = s.name;
      document.getElementById("navProjectName").textContent = s.name;
      const btnProjectZip = document.getElementById("btnDownloadProjectZip");
      if (btnProjectZip) {
        const hasExportable = Boolean(
          (Array.isArray(s.frames) && s.frames.length > 0)
          || s.metrology?.outputs
          || s.cad_cleanup?.download_url
          || s.dual_pass_stitch?.download_url
          || (s.reference_photo_count || 0) > 0
        );
        btnProjectZip.hidden = !hasExportable;
        if (s.id) btnProjectZip.href = `/api/sessions/${encodeURIComponent(s.id)}/export-zip`;
      }
      renderProjectSummaries();
      const isUncalibratedMesh = Boolean(s.metrology && s.metrology.calibrated === false);
      const framesForMode = s.frames || [];
      const anyMarkers = framesForMode.some(f => (f.analysis?.pose?.detected_markers || 0) > 0);
      const isHandheldNoMat = isUncalibratedMesh || (framesForMode.length > 0 && !anyMarkers);
      const matLabel = isHandheldNoMat
        ? "Handheld (No Mat · 1-Click Rescale)"
        : s.mat_preset === "xl_450"
          ? "XL 450 mm Mat (Ø450 mm)"
          : s.mat_preset === "macro" ? "Macro Mat" : "Standard Mat";
      document.getElementById("activeSessionSub").textContent = isHandheldNoMat
        ? `1-Phone Handheld Capture · ${matLabel}`
        : `1-Phone 4-Ring Precision · ${matLabel} · Scale ${Number(s.printer_scale_factor).toFixed(4)}×`;
      syncScanCardHeadings(isHandheldNoMat && !(s.metrology && s.metrology.calibrated));
      syncMatDownloadLinks(s.mat_preset || "standard");
      if (switchedSession && (activeTransport === "wifi" || activeTransport === "mdns")) {
        markWifiQrShown();
      }
      syncTransportUI();

      renderDevices(s.connected_devices || [], { liveView: s.live_view });
      renderCoaching(s.coaching, s);
      renderRigState(s.rig, s.auto_scan);
      pendingAlignmentCameraSync = null;
      syncScanViewportRigOverlay(lastRigSnapshot || s.rig, s.auto_scan);
      const preCad = currentCadModel(s);
      const preScan = scanModel(s);
      const preScanFile = scanBasename(preScan);
      if (preCad && preScan) {
        if (preCad.needsViewAlignmentFetch || cadViewAlignmentVersionFor(s, preCad, preScan.key || preScan.url || "", preScanFile) < 2) {
          ensureCadViewAlignment(s, preCad, preScan.key || preScan.url || "", preScanFile);
        }
        if (typeof refreshCadHeatmapAvailability === "function") {
          refreshCadHeatmapAvailability({ id: preCad.jobId });
        }
      }
      if (switchedSession && Array.isArray(s.frames) && s.frames.length > 0 && !scanModel(s)) {
        const radiusMm = resolveRigVisualDimensions(s.mat_preset, (s.rig || lastRigSnapshot)?.rig_profile).armRadiusMm;
        for (const f of s.frames) {
          const rp = f?.rig_pose;
          const sp = f?.analysis?.pose;
          if (rp && (rp.turntable_deg != null || rp.arm_deg != null)) {
            scanViewport.addCameraFrustum({
              turntable_deg: Number(rp.turntable_deg) || 0,
              arm_deg: Number(rp.arm_deg ?? 25),
              radius_mm: radiusMm,
            });
          } else if (sp?.pose_valid && sp.azimuth_deg != null && sp.elevation_deg != null) {
            scanViewport.addCameraFrustum({
              turntable_deg: Number(sp.azimuth_deg) || 0,
              arm_deg: Number(sp.elevation_deg ?? 25),
              radius_mm: radiusMm,
            });
          }
        }
        const openedAt = projectOpenCount;
        const genAt = liveMeshGeneration;
        const targetSid = s.id;
        projectFetch(`/api/sessions/${encodeURIComponent(targetSid)}/live-mesh`)
          .then(async (res) => {
            if (!res.ok || openedAt !== projectOpenCount || genAt !== liveMeshGeneration || currentSession?.id !== targetSid) return;
            const buf = await res.arrayBuffer();
            if (openedAt !== projectOpenCount || genAt !== liveMeshGeneration || currentSession?.id !== targetSid) return;
            scanViewport.updateLiveMesh(buf, { stage: "hull" });
          })
          .catch(() => {});
      }
      drawRadar(s.coverage);
      const overallPct = Math.round(s.coverage?.overall_coverage_pct ?? 0);
      if (overallPct > 0) {
        document.getElementById("coveragePct").textContent = `${overallPct}% 4-Ring`;
      } else if (isHandheldNoMat) {
        document.getElementById("coveragePct").textContent = `Handheld · ${framesForMode.length} shots`;
      }

      const cov = s.coverage || {};
      const frames = s.frames || [];
      const activePassNum = Number(s.active_scan_pass || 1) === 2 ? 2 : 1;
      const pass1Frames = frames.filter(f => Number(f?.scan_pass || 1) !== 2);
      const pass2Frames = frames.filter(f => Number(f?.scan_pass || 1) === 2);
      const visibleFrames = activePassNum === 2 ? pass2Frames : pass1Frames;
      const totalMarkers = s.mat_preset === "xl_450" ? 24 : 20;
      const hasModel = Boolean(
        s.has_model
        || acceptedCad(s)
        || s.metrology?.outputs?.stl
        || s.metrology?.outputs?.cad_stl
        || s.reconstruction?.status === "completed"
      );
      const hasRebuiltCad = Boolean(acceptedCad(s));
      document.getElementById("statShots").textContent = String(visibleFrames.length);
      document.getElementById("scanShotPill").textContent = hasRebuiltCad
        ? "CAD ✓"
        : (activePassNum === 2
          ? `Side 2 · ${pass2Frames.length} shot${pass2Frames.length === 1 ? "" : "s"}`
          : (frames.length === 0 && hasModel ? "STL ✓" : `${pass1Frames.length} shot${pass1Frames.length === 1 ? "" : "s"}`));

      const nextBar = document.getElementById("scanNextStepBar");
      if (nextBar) {
        if (hasModel) {
          nextBar.style.display = "flex";
          const dims = acceptedCad(s)?.dimensions_mm || s.metrology?.dimensions_mm || s.reconstruction?.metrology?.dimensions_mm;
          const dimStr = dims ? ` (${dims.x} × ${dims.y} × ${dims.z} mm)` : "";
          const badgeEl = document.getElementById("scanNextStepBadge");
          const infoEl = document.getElementById("scanNextStepInfo");
          if (badgeEl) badgeEl.textContent = hasRebuiltCad ? "Rebuilt CAD Ready ✓" : "3D Mesh Ready ✓";
          if (infoEl) {
            infoEl.textContent = hasRebuiltCad
              ? `${s.name || "Part"}${dimStr}`
              : needsRealSize(s)
                ? `${s.name || "Scanned Part"} has no real size yet. Set one known dimension first.`
                : `${s.name || "Scanned Part"}${dimStr}. What do you want to do with it?`;
          }
          renderPrintChoice(s);
          document.getElementById("btnScanBarToCad").textContent = hasRebuiltCad ? "✨ Open CAD workspace" : "✨ Rebuild as CAD";
        } else {
          nextBar.style.display = "none";
        }
      }
      document.getElementById("statRings").textContent = formatRadarRingSummary(cov);
      document.getElementById("statDistance").textContent = cov.mean_distance_mm != null ? `${cov.mean_distance_mm} mm` : "-- mm";
      document.getElementById("statArUco").textContent = cov.mean_markers_locked != null ? `${cov.mean_markers_locked} / ${totalMarkers}` : `-- / ${totalMarkers}`;

      const usable = visibleFrames.filter(f => f.analysis?.verdict !== "reject").length;
      const rejected = visibleFrames.length - usable;
      document.getElementById("frameSummary").textContent = activePassNum === 2
        ? `Side 2: ${usable} / ${visibleFrames.length} usable (Side 1: ${pass1Frames.length} saved)`
        : `${usable} / ${visibleFrames.length} usable`;
      const btnClean = document.getElementById("btnCleanBlurry");
      btnClean.style.display = rejected > 0 ? "inline-block" : "none";
      btnClean.textContent = `Clean ${rejected} Blurry`;
      syncClearAllFrames();
      renderCleanupScanControls(s, lastRigSnapshot, lastAutoScanState);
      syncStudioShellState();

      if (!filmstrip.dataset.delWired) {
        filmstrip.dataset.delWired = "1";
        filmstrip.addEventListener("click", async (ev) => {
          const btn = ev.target?.closest?.(".del-btn");
          if (!btn || !currentSession?.id) return;
          const fid = btn.dataset.id;
          if (!fid) return;
          const resp = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/frames/${encodeURIComponent(fid)}`, { method: "DELETE" });
          if (!resp.ok) showToast("Delete failed", `HTTP ${resp.status}`, "error");
          else await refreshProject();
        });
      }

      if (visibleFrames.length === 0) {
        if (filmstrip.dataset.sessionId !== s.id || filmstrip.dataset.activePass !== String(activePassNum) || !filmstrip.querySelector(".filmstrip-empty")) {
          const emptyMsg = activePassNum === 2
            ? "Flip the part upside down, then start Auto-Scan or capture Side 2 photos inside this project."
            : "Scan the QR code with your iPhone, start an ESP32 Auto-Scan, or drag & drop 48MP HEIC/JPG photos right here.";
          const emptyTitle = activePassNum === 2 ? "No Side 2 photos captured yet" : "No photos captured yet";
          filmstrip.innerHTML = `<div class="filmstrip-empty">
            <div style="font-weight:700;color:var(--text);margin-bottom:4px;">${emptyTitle}</div>
            <div style="font-size:11.5px;">${emptyMsg}</div>
          </div>`;
        }
        filmstrip.dataset.sessionId = s.id;
        filmstrip.dataset.activePass = String(activePassNum);
      } else {
        if (filmstrip.dataset.sessionId !== s.id || filmstrip.dataset.activePass !== String(activePassNum) || filmstrip.querySelector(".filmstrip-empty")) {
          filmstrip.innerHTML = "";
          filmstrip.dataset.sessionId = s.id;
          filmstrip.dataset.activePass = String(activePassNum);
        }
        const existingCards = new Map();
        filmstrip.querySelectorAll(".frame-card[data-frame-id]").forEach(el => {
          existingCards.set(el.dataset.frameId, el);
        });
        const orderedFrames = [...visibleFrames].reverse();
        const wantedIds = new Set(orderedFrames.map(f => String(f.id)));
        existingCards.forEach((el, id) => {
          if (!wantedIds.has(id)) el.remove();
        });
        let anchor = filmstrip.firstElementChild;
        for (const f of orderedFrames) {
          const fid = String(f.id);
          let card = existingCards.get(fid);
          if (!card) {
            const verdict = f.analysis?.verdict || "pass";
            const q = f.analysis?.quality || {};
            const qScore = f.analysis?.quality_score;
            const p = f.analysis?.pose || {};
            const isMotorizedAuto = Boolean(
              f.rig_pose?.from_autoscan === true && f.rig_pose?.manual_arm === false && f.rig_pose?.arm_deg != null
            );
            const rawElev = isMotorizedAuto
              ? Number(f.rig_pose.arm_deg)
              : ((p.pose_valid && p.elevation_deg != null)
                ? Number(p.elevation_deg)
                : (f.motion_meta?.tilt_elevation_deg != null
                  ? Number(f.motion_meta.tilt_elevation_deg)
                  : (f.rig_pose?.arm_deg != null ? Number(f.rig_pose.arm_deg) : null)));
            const elev = rawElev != null && Number.isFinite(rawElev) ? Math.round(rawElev) : null;
            const bandLabel = elev == null
              ? "48MP"
              : (elev < 22.5 ? `Low ${elev}°` : (elev < 38 ? `Mid-Low ${elev}°` : (elev < 54 ? `Mid-High ${elev}°` : `High ${elev}°`)));
            const bandCls = elev == null
              ? "b-a"
              : (elev < 22.5 ? "b-a" : (elev < 38 ? "b-b" : (elev < 54 ? "b-v" : "b-pass")));
            card = document.createElement("div");
            card.className = `frame-card ${verdict}`;
            card.dataset.frameId = fid;
            card.innerHTML = `
              <button class="del-btn" aria-label="Delete frame" title="Delete frame" data-id="${escHtml(fid)}">×</button>
              <img src="${escHtml(f.thumb_url)}" loading="lazy" decoding="async" alt="Frame" />
              <div class="frame-meta">
                <div style="display:flex;justify-content:space-between;align-items:center;">
                  <span class="badge ${bandCls}">${bandLabel}</span>
                  <span class="badge b-${verdict}">${qScore != null ? qScore + "/100" : verdict.toUpperCase()}</span>
                </div>
                <div style="color:var(--muted);">
                  ${escHtml(f.pair_id || "shot")} · ${p.detected_markers ?? 0} mk · ${elev != null ? elev + "°" : "--"}
                </div>
                <div style="color:var(--muted);">
                  Sharp ${Math.round(q.sharpness_global ?? 0)} · Glare ${q.specular_clip_pct ?? 0}%
                </div>
              </div>
            `;
          }
          if (card !== anchor) {
            filmstrip.insertBefore(card, anchor);
          } else {
            anchor = anchor.nextElementSibling;
          }
        }
      }

      if (s.reconstruction) renderJob(s.reconstruction);
      else if (reconJobState.status !== "idle") resetReconMonitor();
      const reconRunning = ["queued", "running"].includes(String(s.reconstruction?.status || "").toLowerCase());
      if (s.metrology) {
        renderMetrology(s.metrology, s.id, switchedSession);
        if (visibleFrames.length === 0 && !reconRunning) {
          liveMeshGeneration += 1;
          lastLiveMeshSeq = 0;
          scanViewport.clearLiveMesh();
          scanViewport.clearCameraFrustums();
        }
      } else {
        lastMetrologyDims = null;
        document.getElementById("metrologyBox").style.display = "none";
        document.getElementById("metPrinterFitBox").style.display = "none";
        lastFitHud = null;
        paintFitHuds();
        document.getElementById("orthoDebugLink").style.display = "none";
        const rescaleCard = document.getElementById("uncalibratedRescaleCard");
        if (rescaleCard) rescaleCard.classList.remove("show");
        const btnJump = document.getElementById("btnJumpToRescale");
        if (btnJump) btnJump.style.display = "none";
        const scan = scanModel(s);
        if (scan) {
          showScanModel(scan, { force: switchedSession });
          document.getElementById("viewerDimsHud").textContent = scan.label;
          if (scan.dims) {
            lastMetrologyDims = scan.dims;
            checkPrinterFitForActivePart();
          }
          if (visibleFrames.length === 0 && !reconRunning) {
            liveMeshGeneration += 1;
            lastLiveMeshSeq = 0;
            scanViewport.clearLiveMesh();
            scanViewport.clearCameraFrustums();
          }
        } else if (visibleFrames.length === 0 && !reconRunning) {
          clearStudioMesh();
          cadViewport.clearScanGhost?.();
        }
        syncCadViewportFromSession(s, switchedSession);
      }
      renderProTools(s);
      renderFlipWorkflowUI(s);
      hydrateProjectBriefFromSession(s, { switchedSession });
      renderAutopilotUI(s);
      renderWorkflowCheckpointsUI(s);
      renderPrescanSetupUI(s);
      syncSaveAsDefaultButton();
      if (s.active_vision_activity !== undefined) {
        applyActiveVisionActivity(s.active_vision_activity || null);
      } else {
        renderAiRigLiveUI();
      }
      if (typeof syncCadContinuationBar === "function") syncCadContinuationBar(s);
    }

    let lastAutopilotCadNotifyKey = null;

    function isActiveElementTextInput() {
      const ae = typeof document !== "undefined" ? document.activeElement : null;
      if (!ae) return false;
      const tag = String(ae.tagName || "").toUpperCase();
      return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || Boolean(ae.isContentEditable);
    }

    function getProjectSupportMaterial() {
      const multi = currentSession?.auto_pipeline?.multi_material;
      return normalizeSupportMaterial(multi ? multi.support : studioDefaults.default_support_material);
    }

    function getProjectCheckpoints() {
      const raw = currentSession?.auto_pipeline?.checkpoints;
      return normalizeCheckpoints(raw !== undefined ? raw : studioDefaults.default_checkpoints);
    }

    let checkpointBusyGate = null;
    let checkpointBlockedGates = [];
    let checkpointBlockedSessionId = null;
    let prescanSetupBusy = false;
    let lastAutoOpenedPrescanKey = null;

    function renderPrescanSetupUI(sessionArg = currentSession) {
      const bannerEl = document.getElementById("prescanSetupBanner");
      const ps = sessionArg?.prescan_setup || null;
      const opticsPlan = sessionArg?.auto_pipeline?.prescan_optics_plan || null;
      if (bannerEl) {
        renderPrescanSetupBanner(document, bannerEl, {
          prescanSetup: ps,
          opticsPlan,
          busy: prescanSetupBusy,
          onPartRemoved: () => { void sendPrescanCalibrationAck("part_removed"); },
          onOverrideSkip: () => { void sendPrescanCalibrationAck("override_skip"); },
          onPartReplaced: () => { void sendPrescanCalibrationAck("part_replaced"); },
          onCancel: () => { void cancelPrescanSetupFlow(); },
          onOpenChat: () => { agentChatRef?.setOpen?.(true, { focusInput: true }); },
        });
      }
      agentChatRef?.syncFromPrescanSetup?.(ps);
      const psStatus = String(ps?.status || "").toLowerCase();
      if (sessionArg?.id && (psStatus === "probing" || psStatus === "awaiting_agent")) {
        const autoKey = `${sessionArg.id}:${ps.run_id || ps.updated_at || "active"}`;
        if (lastAutoOpenedPrescanKey !== autoKey) {
          lastAutoOpenedPrescanKey = autoKey;
          if (typeof announceRunBrief === "function") {
            announceRunBrief("AI Pre-Scan Setup", { runKey: ps.run_id || "" });
          }
          if (typeof window !== "undefined" && Number(window.innerWidth || 0) >= 900) {
            agentChatRef?.setOpen?.(true);
          }
        }
      }
    }

    async function sendPrescanCalibrationAck(action) {
      if (!currentSession?.id || prescanSetupBusy) return;
      prescanSetupBusy = true;
      renderPrescanSetupUI(currentSession);
      try {
        const res = await projectFetch(
          `/api/sessions/${encodeURIComponent(currentSession.id)}/prescan-setup/calibration-ack`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action }),
          }
        );
        const out = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast("Pre-scan calibration step failed", out.detail || res.statusText, "error");
          return;
        }
        if (currentSession && out.prescan_setup) {
          currentSession.prescan_setup = out.prescan_setup;
        }
        if (currentSession && out.applied_plan && currentSession.auto_pipeline) {
          currentSession.auto_pipeline.prescan_optics_plan = out.applied_plan;
        }
        if (out.auto_scan) {
          renderRigState(null, out.auto_scan);
        }
        if (action === "part_removed") {
          showToast("Empty platter calibrated ✓", "Place the part back on the turntable and click Start Scan.", "ok");
        } else if (action === "override_skip") {
          showToast("Calibration skipped", out.scan_started ? "Starting 360° scan with locked AI optics…" : "AI optics plan locked.", "ok");
        } else if (action === "part_replaced") {
          showToast("Scan started ✓", "Capturing 360° scan with calibrated scale and locked AI optics.", "ok");
        }
      } catch (err) {
        if (!(err instanceof ProjectChanged)) {
          showToast("Pre-scan calibration error", String(err?.message || err), "error");
        }
      } finally {
        prescanSetupBusy = false;
        renderPrescanSetupUI(currentSession);
      }
    }

    async function cancelPrescanSetupFlow() {
      if (!currentSession?.id || prescanSetupBusy) return;
      prescanSetupBusy = true;
      renderPrescanSetupUI(currentSession);
      try {
        const res = await projectFetch(
          `/api/sessions/${encodeURIComponent(currentSession.id)}/prescan-setup/cancel`,
          { method: "POST" }
        );
        const out = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast("Could not cancel pre-scan setup", out.detail || res.statusText, "error");
          return;
        }
        if (currentSession && out.prescan_setup) {
          currentSession.prescan_setup = out.prescan_setup;
        }
        showToast("AI Pre-Scan Setup cancelled", "Camera optics reset to 1.0× default.", "ok");
      } catch (err) {
        if (!(err instanceof ProjectChanged)) {
          showToast("Pre-scan cancel error", String(err?.message || err), "error");
        }
      } finally {
        prescanSetupBusy = false;
        renderPrescanSetupUI(currentSession);
      }
    }

    function renderWorkflowCheckpointsUI(sessionArg = currentSession) {
      const bannerEl = document.getElementById("workflowCheckpointBanner");
      if (!bannerEl) return;
      if (sessionArg?.id !== checkpointBlockedSessionId) {
        checkpointBlockedGates = [];
        checkpointBlockedSessionId = sessionArg?.id || null;
      }
      renderCheckpointApprovalBanner(document, bannerEl, {
        session: sessionArg,
        busyGate: checkpointBusyGate,
        blockedGates: checkpointBlockedGates,
        onApprove: (gateId, _btn, opts) => { void approveWorkflowCheckpoint(gateId, opts); },
        onInspect: (gateInfo) => {
          studioShellRef?.setStage?.(gateInfo.inspect_stage || 1);
          if (gateInfo.inspect_layer) studioShellRef?.setStageLayer?.(gateInfo.inspect_layer, { userInitiated: true });
        },
        onRequestChanges: () => {
          studioShellRef?.setStage?.(2);
          agentChatRef?.focusComposer?.();
        },
        onReset: (gateId) => { void resetWorkflowCheckpoint(gateId); },
      });
    }

    function handleCheckpointBlockedResponse(res, errBody) {
      if (!res || res.status !== 409 || !errBody || !errBody.checkpoint_required) return false;
      if (currentSession && errBody.workflow_checkpoints) {
        currentSession.checkpoint_summary = errBody.workflow_checkpoints;
      }
      const nextBlocked = [];
      if (Array.isArray(errBody.unapproved_gates)) {
        for (const gid of errBody.unapproved_gates) {
          if (CHECKPOINT_IDS.includes(gid) && !nextBlocked.includes(gid)) nextBlocked.push(gid);
        }
      }
      if (errBody.checkpoint && CHECKPOINT_IDS.includes(errBody.checkpoint) && !nextBlocked.includes(errBody.checkpoint)) {
        nextBlocked.unshift(errBody.checkpoint);
      }
      checkpointBlockedGates = nextBlocked;
      checkpointBlockedSessionId = currentSession?.id || null;
      renderWorkflowCheckpointsUI(currentSession);
      const bannerEl = document.getElementById("workflowCheckpointBanner");
      bannerEl?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
      showToast(
        "Checkpoint approval required",
        errBody.detail || `Approve the ${errBody.checkpoint_label || "workflow"} checkpoint before continuing.`,
        "warn",
        7000
      );
      return true;
    }

    async function approveWorkflowCheckpoint(gateId, opts = {}) {
      if (!currentSession?.id || !gateId || checkpointBusyGate) return;
      checkpointBusyGate = gateId;
      renderWorkflowCheckpointsUI(currentSession);
      try {
        const alsoApprove = Array.isArray(opts?.alsoApprove)
          ? opts.alsoApprove.filter((g) => CHECKPOINT_IDS.includes(g) && g !== gateId)
          : [];
        const body = { resume: true };
        if (alsoApprove.length) body.also_approve = alsoApprove;
        const res = await projectFetch(
          `/api/sessions/${encodeURIComponent(currentSession.id)}/checkpoints/${encodeURIComponent(gateId)}/approve`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          }
        );
        const out = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast("Checkpoint approval failed", out.detail || res.statusText, "error");
          return;
        }
        checkpointBlockedGates = [];
        if (currentSession && out.checkpoint_summary) {
          currentSession.checkpoint_summary = out.checkpoint_summary;
        }
        const resumedList = Array.isArray(out.resumed) ? out.resumed : [];
        const resumedBlocked = resumedList.find((r) => r && r.checkpoint_required);
        if (resumedBlocked) {
          showToast(
            "Approved — next checkpoint waiting",
            resumedBlocked.error || `Approve '${resumedBlocked.checkpoint}' to continue.`,
            "warn",
            6000
          );
        } else {
          showToast(
            alsoApprove.length ? "Checkpoints approved ✓" : "Checkpoint approved ✓",
            resumedList.length > 0 ? "Gate is green — continuing queued workflow step(s)." : "Gate is now green.",
            "ok",
            4500
          );
        }
        await refreshProject();
      } catch (err) {
        if (!(err instanceof ProjectChanged)) {
          showToast("Checkpoint approval failed", String(err?.message || err), "error");
        }
      } finally {
        checkpointBusyGate = null;
        renderWorkflowCheckpointsUI(currentSession);
      }
    }

    async function resetWorkflowCheckpoint(gateId) {
      if (!currentSession?.id || !gateId) return;
      try {
        const res = await projectFetch(
          `/api/sessions/${encodeURIComponent(currentSession.id)}/checkpoints/${encodeURIComponent(gateId)}/reset`,
          { method: "POST" }
        );
        const out = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast("Could not reset checkpoint", out.detail || res.statusText, "error");
          return;
        }
        if (currentSession && out.checkpoint_summary) {
          currentSession.checkpoint_summary = out.checkpoint_summary;
        }
        renderWorkflowCheckpointsUI(currentSession);
        studioShellRef?.syncStage1Panel?.();
        showToast(
          "Checkpoint reset",
          "Approval will be requested again before continuing.",
          "info",
          6000,
          { label: "Undo", onClick: () => { void approveWorkflowCheckpoint(gateId); } }
        );
      } catch (err) {
        if (!(err instanceof ProjectChanged)) {
          showToast("Could not reset checkpoint", String(err?.message || err), "error");
        }
      }
    }

    function getCurrentBriefSnapshot() {
      const matEl = document.getElementById("cadMaterial");
      const revEl = document.getElementById("cadRequireReview");
      const flags = Object.keys(CAD_FEATURE_FLAG_LABELS).filter((f) => cadContextFlags.has(f));
      return {
        material: matEl?.value || studioDefaults.default_material,
        supportMaterial: getProjectSupportMaterial(),
        checkpoints: getProjectCheckpoints(),
        skipAutoPipelines: Boolean(currentSession?.auto_pipeline?.skip_auto_pipelines),
        goal: cadContextGoal || studioDefaults.default_cad_goal,
        includeScanPhotos: true,
        scanPhotoCount: Number(studioDefaults.default_cad_scan_photo_count || 8),
        requireReview: revEl ? Boolean(revEl.checked) : studioDefaults.require_independent_review,
        surfaceMode: activeSurfaceMode || studioDefaults.default_surface_mode,
        captureProfile: activeCaptureProfile || studioDefaults.default_capture_profile,
        featureFlags: flags,
      };
    }

    function syncSaveAsDefaultButton() {
      const btn = document.getElementById("btnSaveCadAsDefault");
      if (!btn) return;
      btn.hidden = !differsFromStudioDefaults(getCurrentBriefSnapshot(), studioDefaults);
    }

    function hydrateStudioDefaultsToForm({ preserveCadContext = false } = {}) {
      const defs = normalizeStudioDefaults(studioDefaults);
      const matEl = document.getElementById("cadMaterial");
      if (matEl) matEl.value = defs.default_material;
      const revEl = document.getElementById("cadRequireReview");
      if (revEl) revEl.checked = Boolean(defs.require_independent_review);

      activeSurfaceMode = defs.default_surface_mode;
      activeCaptureProfile = defs.default_capture_profile;
      if (typeof syncCaptureProfileAndSurfaceUi === "function") syncCaptureProfileAndSurfaceUi();

      if (!preserveCadContext) {
        if (typeof setCadRebuildGoal === "function") {
          setCadRebuildGoal(defs.default_cad_goal, { markDirty: false });
        }
        cadContextFlags.clear();
        defs.default_cad_feature_flags.forEach((f) => cadContextFlags.add(f));
        const flagsGroup = document.getElementById("cadFeatureFlagsGroup");
        if (flagsGroup) {
          flagsGroup.querySelectorAll(".cad-flag-chip").forEach((btn) => {
            syncCadFlagChip(btn, cadContextFlags.has(btn.dataset.flag));
          });
        }
        if (typeof updateCadContextBadge === "function") updateCadContextBadge();
        cadContextDirty = false;
      }
      syncSaveAsDefaultButton();
    }

    function hydrateProjectBriefFromSession(s, { switchedSession = false } = {}) {
      if (!s || typeof s !== "object") return;
      const dirty = isFormDirty({
        cadContextDirty,
        cadConnectorFormDirty: false,
        resumeUserEdited: false,
        failedResumeUserEdited: false,
        activeElementIsInput: isActiveElementTextInput(),
      });
      if (!switchedSession && dirty) return;

      const ap = s.auto_pipeline && typeof s.auto_pipeline === "object" ? s.auto_pipeline : {};
      const ctx = (s.last_cad_context && typeof s.last_cad_context === "object")
        ? s.last_cad_context
        : (ap.cad_context && typeof ap.cad_context === "object" ? ap.cad_context : null);
      const defs = normalizeStudioDefaults(studioDefaults);

      if (switchedSession || !cadContextDirty) {
        const matVal = STUDIO_MATERIALS.includes(ap.material) ? ap.material : defs.default_material;
        const matEl = document.getElementById("cadMaterial");
        if (matEl) matEl.value = matVal;

        const goalVal = ap.cad_goal || ctx?.rebuild_goal || defs.default_cad_goal;
        if (typeof setCadRebuildGoal === "function") {
          setCadRebuildGoal(goalVal, { markDirty: false });
        }

        const reqRev = typeof ap.cad_require_review === "boolean"
          ? ap.cad_require_review
          : defs.require_independent_review;
        const revEl = document.getElementById("cadRequireReview");
        if (revEl) revEl.checked = reqRev;

        if (switchedSession && typeof ap.notes === "string") {
          setProjectNotes(ap.notes);
        }
        if (switchedSession) {
          const savedRecipe = ["fast", "high", "ultra", "maximum"].includes(ap.scan_recipe) ? ap.scan_recipe : "high";
          selectScanPreset(savedRecipe === "fast" ? "draft_15s" : (savedRecipe === "ultra" || savedRecipe === "maximum") ? "extreme_multi" : "cad_precision", { syncRecipe: false });
          const recipeEl = document.getElementById("autoScanRecipe");
          if (recipeEl) recipeEl.value = savedRecipe;
          const shotsEl = document.getElementById("manualArmShotsSelect");
          if (shotsEl && [12, 18, 24, 36].includes(ap.manual_shots_per_ring)) shotsEl.value = String(ap.manual_shots_per_ring);
          const savedMp = normalizePolyBudget(ap.recon_max_polys);
          if (savedMp > 0 && typeof applyReconMaxPolysToUi === "function") {
            applyReconMaxPolysToUi(savedMp);
          } else if (typeof renderReconPolyImpact === "function") {
            renderReconPolyImpact();
          }
        } else if (typeof renderReconPolyImpact === "function") {
          renderReconPolyImpact();
        }

        if (s.surface_mode === "standard" || s.surface_mode === "smooth_plastic") {
          activeSurfaceMode = s.surface_mode;
        } else if (switchedSession) {
          activeSurfaceMode = defs.default_surface_mode;
        }
        if (typeof s.capture_profile === "string" && s.capture_profile) {
          activeCaptureProfile = s.capture_profile;
        } else if (switchedSession) {
          activeCaptureProfile = defs.default_capture_profile;
        }
        if (typeof syncCaptureProfileAndSurfaceUi === "function") {
          syncCaptureProfileAndSurfaceUi();
        }
        if (!cadConnectorFormDirty) {
          const apProv = typeof ap.cad_ai_provider === "string" ? ap.cad_ai_provider.trim() : "";
          const apModel = typeof ap.cad_model === "string" ? ap.cad_model.trim() : "";
          if (apProv) {
            const provEl = document.getElementById("cadAiProvider");
            if (provEl) provEl.value = apProv;
          }
          if (apModel) {
            const modelEl = document.getElementById("cadAiModel");
            if (modelEl) modelEl.value = apModel;
          }
        }

        if (ctx && typeof hydrateCadContextFromSession === "function") {
          hydrateCadContextFromSession(s, { force: switchedSession });
        } else if (switchedSession) {
          cadContextFlags.clear();
          defs.default_cad_feature_flags.forEach((f) => cadContextFlags.add(f));
          const flagsGroup = document.getElementById("cadFeatureFlagsGroup");
          if (flagsGroup) {
            flagsGroup.querySelectorAll(".cad-flag-chip").forEach((btn) => {
              syncCadFlagChip(btn, cadContextFlags.has(btn.dataset.flag));
            });
          }
          if (typeof updateCadContextBadge === "function") updateCadContextBadge();
          cadContextDirty = false;
        }
      }
    }

    function applyBriefToTab2Form(brief) {
      if (!brief || typeof brief !== "object") return;
      const nameEl = document.getElementById("cadPartName");
      if (nameEl && typeof brief.projectName === "string" && brief.projectName.trim()) {
        nameEl.value = brief.projectName.trim();
      }
      const matEl = document.getElementById("cadMaterial");
      if (matEl && STUDIO_MATERIALS.includes(brief.material)) {
        matEl.value = brief.material;
      }
      if (typeof setCadRebuildGoal === "function" && brief.goal) {
        setCadRebuildGoal(brief.goal, { markDirty: false });
      }
      const purposeEl = document.getElementById("cadPurpose");
      if (purposeEl && typeof brief.purpose === "string") {
        purposeEl.value = brief.purpose.trim().slice(0, 400);
      }
      if (Array.isArray(brief.featureFlags)) {
        cadContextFlags.clear();
        brief.featureFlags.forEach((f) => {
          if (Object.prototype.hasOwnProperty.call(CAD_FEATURE_FLAG_LABELS, f)) {
            cadContextFlags.add(f);
          }
        });
        const flagsGroup = document.getElementById("cadFeatureFlagsGroup");
        if (flagsGroup) {
          flagsGroup.querySelectorAll(".cad-flag-chip").forEach((btn) => {
            syncCadFlagChip(btn, cadContextFlags.has(btn.dataset.flag));
          });
        }
      }
      const revEl = document.getElementById("cadRequireReview");
      if (revEl && typeof brief.requireReview === "boolean") {
        revEl.checked = brief.requireReview;
      }
      if (brief.surfaceMode === "standard" || brief.surfaceMode === "smooth_plastic") {
        activeSurfaceMode = brief.surfaceMode;
      }
      if (typeof brief.captureProfile === "string" && brief.captureProfile) {
        activeCaptureProfile = brief.captureProfile;
      }
      if (typeof syncCaptureProfileAndSurfaceUi === "function") syncCaptureProfileAndSurfaceUi();
      if (typeof updateCadContextBadge === "function") updateCadContextBadge();
      cadContextDirty = false;
      syncSaveAsDefaultButton();
      if (currentSession) renderAutopilotUI(currentSession);
    }

    function buildAutopilotReadinessContext(sessionArg = currentSession) {
      const s = sessionArg || currentSession || {};
      const ap = s.auto_pipeline || {};
      const cfg = cadAgentStatus?.config || {};
      const apProv = typeof ap.cad_ai_provider === "string" ? ap.cad_ai_provider.trim() : "";
      const apModel = typeof ap.cad_model === "string" ? ap.cad_model.trim() : "";
      const providerId = String(apProv || cfg.ai_provider || document.getElementById("cadAiProvider")?.value || "").trim();
      const adapterId = String(cfg.cad_adapter || selectedCadAdapter || "solidcraft").trim();
      const modelId = String(
        apProv
          ? (apModel || (providerId === cfg.ai_provider ? cfg.model : "") || "")
          : (apModel || cfg.model || document.getElementById("cadAiModel")?.value || "")
      ).trim();
      const providersList = Array.isArray(cadAgentStatus?.providers) ? cadAgentStatus.providers : [];
      let providerConfigured = cadAgentStatus ? Boolean(cadAgentStatus.configured) : true;
      if (apProv && apProv !== String(cfg.ai_provider || "").trim()) {
        const pMeta = providersList.find((p) => p && p.id === apProv);
        providerConfigured = !providerNeedsKey(apProv, "") && (pMeta?.available !== false);
      }
      const printerObj = getActivePrinterObj();
      const calObj = lastRigCalibration || lastRigSnapshot?.rig_calibration || s.rig_calibration || null;
      const calRms = Number(calObj?.reprojection_rms_mm ?? calObj?.rms_mm);
      const rigCalibrated = Boolean(calObj && calObj.valid !== false && Number.isFinite(calRms) && calRms >= 0);
      const matPreset = String(s.mat_preset || "standard");
      const confirmScale1to1 = Boolean(
        document.getElementById("cadConfirmScale1to1")?.checked || s.metrology?.calibrated === true
      );
      const avEnabled = Boolean(activeVisionStatus?.control_enabled ?? cadAgentStatus?.ai_rig_control_enabled);
      const avArmed = Boolean(activeVisionStatus?.session_armed || s.active_vision_armed);
      const aiNbvInfill = Boolean(document.getElementById("chkAutopilotNbv")?.checked ?? ap.ai_nbv_infill);
      const autoCad = Boolean(document.getElementById("chkAutopilotCad")?.checked ?? ap.auto_cad ?? true);
      const presetHintText = String(document.getElementById("heroScanPresetHint")?.textContent || "").trim();

      return {
        projectName: (document.getElementById("cadPartName")?.value || s.name || "").trim(),
        matPreset,
        rigCalibrated,
        confirmScale1to1,
        surfaceMode: activeSurfaceMode,
        captureProfile: activeCaptureProfile,
        presetSummary: presetHintText,
        printers: Array.isArray(printersCatalog) ? printersCatalog : [],
        activePrinterId,
        printerName: printerObj?.name || "",
        material: document.getElementById("cadMaterial")?.value || studioDefaults.default_material,
        supportMaterial: getProjectSupportMaterial(),
        checkpoints: getProjectCheckpoints(),
        skipAutoPipelines: Boolean(ap.skip_auto_pipelines),
        goal: cadContextGoal || studioDefaults.default_cad_goal,
        purpose: (document.getElementById("cadPurpose")?.value || "").trim(),
        notes: projectNotesValue().trim(),
        featureFlags: Object.keys(CAD_FEATURE_FLAG_LABELS).filter((f) => cadContextFlags.has(f)),
        includeScanPhotos: true,
        scanPhotoCount: Number(studioDefaults.default_cad_scan_photo_count || 8),
        requireReview: Boolean(document.getElementById("cadRequireReview")?.checked ?? studioDefaults.require_independent_review),
        provider: providerId,
        model: modelId,
        providers: providersList,
        adapter: adapterId,
        providerConfigured,
        codeExecEnabled: Boolean(cadAgentStatus?.code_exec_enabled),
        needsLocalExec: LOCAL_AGENT_PROVIDERS.has(providerId),
        avEnabled,
        avArmed,
        aiNbvInfill,
        autoCad,
        studioDefaults,
        autoPipeline: ap,
      };
    }

    function onCadBriefFormChanged() {
      syncSaveAsDefaultButton();
      if (currentSession) renderAutopilotUI(currentSession);
      if (preflightModalRef) preflightModalRef.refresh();
      studioShellRef?.syncStage1Panel?.();
    }

    // The project's notes for the agent. "Continue Current CAD" borrows #cadNotes for one change request, so the
    // notes are kept here meanwhile and come back when the box belongs to the project again.
    let projectNotesText = "";
    let cadNotesHoldProject = true;

    function projectNotesValue() {
      return cadNotesHoldProject ? (document.getElementById("cadNotes")?.value || "") : projectNotesText;
    }

    function setProjectNotes(text) {
      projectNotesText = String(text || "");
      const el = document.getElementById("cadNotes");
      if (el && cadNotesHoldProject) el.value = projectNotesText;
    }

    function handCadNotesOver() {
      const el = document.getElementById("cadNotes");
      const holdProject = cadContinuationMode !== "continue";
      if (!el || holdProject === cadNotesHoldProject) return;
      if (holdProject) {
        el.value = projectNotesText;
      } else {
        projectNotesText = el.value;
        el.value = "";
      }
      cadNotesHoldProject = holdProject;
    }

    /** Show the notes box where it lives now: next to the change request, or in Scan & Mesh. */
    function focusCadNotes(prefill = "") {
      if (!cadNotesHoldProject) {
        const el = document.getElementById("cadNotes");
        if (prefill && !el.value.trim()) el.value = prefill;
        el.scrollIntoView({ behavior: "smooth", block: "center" });
        el.focus();
        return;
      }
      if (prefill && !projectNotesValue().includes(prefill)) {
        setProjectNotes([projectNotesValue().trim(), prefill].filter(Boolean).join("\n"));
        persistAutopilotSettings();
      }
      studioShellRef?.focusProjectNotes?.();
    }

    /** One line with what the next AI run gets: material, goal and notes. */
    function runBriefSettings() {
      const goal = document.querySelector('#cadGoalGroup button[aria-checked="true"]')?.textContent?.trim();
      return [
        document.getElementById("cadMaterial")?.value,
        goal,
        activeSurfaceMode === "smooth_plastic" ? "Smooth plastic" : "",
      ].filter(Boolean);
    }

    /** Show in Agent Chat what a run was started with. Without notes there is nothing to announce. */
    function announceRunBrief(label, { notes = projectNotesValue(), runKey = "" } = {}) {
      return agentChatRef?.announceRunBrief({ label, runKey, notes, settings: runBriefSettings() }) || null;
    }

    function renderAutopilotUI(s) {
      const chkEn = document.getElementById("chkAutopilotEnabled");
      const badge = document.getElementById("autopilotBadge");
      const optsBox = document.getElementById("autopilotOptions");
      const chkNbv = document.getElementById("chkAutopilotNbv");
      const selNbvViews = document.getElementById("autopilotNbvViews");
      const nbvHint = document.getElementById("autopilotNbvHint");
      const rigArmBox = document.getElementById("autopilotRigArmBox");
      const rigArmBadge = document.getElementById("autopilotRigArmBadge");
      const rigArmHint = document.getElementById("autopilotRigArmHint");
      const btnOpenSettings = document.getElementById("btnAutopilotOpenSettings");
      const btnAddShots = document.getElementById("btnAutopilotAddShots");
      const btnArm = document.getElementById("btnAutopilotArmRig");
      const chkClean = document.getElementById("chkAutopilotClean");
      const chkCad = document.getElementById("chkAutopilotCad");
      const cadHint = document.getElementById("autopilotCadHint");
      const cadSummary = document.getElementById("autopilotCadSummary");
      const cadPillsEl = document.getElementById("autopilotCadPills");
      const warnStripEl = document.getElementById("autopilotReadinessWarn");
      const chkQuiet = document.getElementById("chkAutopilotQuiet");
      const banner = document.getElementById("autopilotStatusBanner");
      if (!s || !chkEn) return;

      const ap = s.auto_pipeline || {};
      const enabled = Boolean(ap.enabled);
      const needsRigArm = Boolean(ap.ai_nbv_infill || ap.auto_cad);
      const avEnabled = Boolean(activeVisionStatus?.control_enabled);
      const avArmed = Boolean(activeVisionStatus?.session_armed || s.active_vision_armed);

      chkEn.checked = enabled;
      if (optsBox) optsBox.hidden = !enabled;
      if (badge) {
        if (!enabled) {
          badge.className = "badge b-muted";
          badge.textContent = "Off";
        } else if (needsRigArm && !avEnabled) {
          badge.className = "badge b-a";
          badge.textContent = "Needs Settings";
        } else if (needsRigArm && !avArmed) {
          badge.className = "badge b-a";
          badge.textContent = "Arm Rig Needed";
        } else if (avArmed) {
          badge.className = "badge b-pass";
          badge.textContent = "On · Rig Armed";
        } else {
          badge.className = "badge b-pass";
          badge.textContent = "On";
        }
      }
      if (chkNbv) chkNbv.checked = Boolean(ap.ai_nbv_infill);
      if (selNbvViews && ap.nbv_max_views) selNbvViews.value = String(ap.nbv_max_views);
      if (chkClean) chkClean.checked = ap.clean_mesh !== false;
      if (chkCad) chkCad.checked = Boolean(ap.auto_cad);
      if (chkQuiet) chkQuiet.checked = Boolean(ap.quiet_until_final);

      if (nbvHint) {
        if (!ap.ai_nbv_infill) {
          nbvHint.textContent = "";
          nbvHint.hidden = true;
        } else if (!avEnabled) {
          nbvHint.hidden = false;
          nbvHint.textContent = "Enable AI Rig Control in CAD Settings first so NBV infill can run.";
        } else if (!avArmed) {
          nbvHint.hidden = false;
          nbvHint.textContent = "Arm the rig below before pressing Start so NBV infill isn't skipped.";
        } else {
          nbvHint.hidden = false;
          nbvHint.textContent = "AI Active Vision NBV infill ready.";
        }
      }
      if (rigArmBox) {
        rigArmBox.hidden = !(enabled && needsRigArm);
      }
      if (rigArmBadge && rigArmHint && btnOpenSettings && btnArm) {
        if (!avEnabled) {
          rigArmBadge.className = "badge b-a";
          rigArmBadge.textContent = "Settings Off";
          rigArmHint.textContent = "AI Rig Control is off in CAD Settings — enable it so Autopilot can run AI infill & CAD close-ups.";
          btnOpenSettings.hidden = false;
          if (btnAddShots) btnAddShots.hidden = true;
          btnArm.hidden = true;
        } else if (!avArmed) {
          rigArmBadge.className = "badge b-a";
          rigArmBadge.textContent = "Rig Unarmed";
          rigArmHint.textContent = "Arm this project before scanning so AI can move the rig for mesh infill & CAD close-ups.";
          btnOpenSettings.hidden = true;
          if (btnAddShots) btnAddShots.hidden = true;
          btnArm.hidden = false;
          btnArm.className = "sm emerald";
          btnArm.textContent = "Arm AI Rig Control";
        } else {
          const used = Number.isFinite(Number(activeVisionStatus?.shots_used)) ? Number(activeVisionStatus.shots_used) : 0;
          const max = Number.isFinite(Number(activeVisionStatus?.max_shots)) ? Number(activeVisionStatus.max_shots) : 12;
          const maxCap = Math.max(24, Number(activeVisionStatus?.max_shots_user_cap || 100));
          rigArmBadge.className = "badge b-pass";
          rigArmBadge.textContent = "Rig Armed ✓";
          rigArmHint.textContent = `AI rig control armed (${used}/${max} shots used).`;
          btnOpenSettings.hidden = true;
          if (btnAddShots) btnAddShots.hidden = max >= maxCap;
          btnArm.hidden = false;
          btnArm.className = "sm ghost";
          btnArm.textContent = "Disarm";
        }
      }
      if (cadHint) {
        cadHint.hidden = !(enabled && ap.auto_cad);
        cadHint.textContent = "Uses your configured Mesh → CAD AI provider & adapter automatically.";
      }
      if (cadSummary) {
        const showSummary = Boolean(enabled && ap.auto_cad);
        cadSummary.hidden = !showSummary;
        if (showSummary) {
          const readiness = computeAutopilotReadiness(buildAutopilotReadinessContext(s));
          if (cadPillsEl) {
            const pillNodes = readiness.pills.map((p) => {
              const btn = document.createElement("button");
              btn.type = "button";
              btn.className = `badge ${p.cls}`;
              btn.textContent = p.label;
              btn.dataset.pillKey = p.key;
              btn.addEventListener("click", () => {
                preflightModalRef?.open({ mode: "edit_brief", focusField: p.focusField, triggerEl: btn });
              });
              return btn;
            });
            cadPillsEl.replaceChildren(...pillNodes);
          }
          if (warnStripEl) {
            if (readiness.warnings.length > 0) {
              const warnNodes = readiness.warnings.map((w) => {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = `badge ${w.cls}`;
                btn.textContent = w.text;
                btn.dataset.warnKey = w.key;
                btn.addEventListener("click", () => {
                  preflightModalRef?.open({ mode: "edit_brief", focusField: w.focusField, triggerEl: btn });
                });
                return btn;
              });
              warnStripEl.replaceChildren(...warnNodes);
              warnStripEl.hidden = false;
            } else {
              warnStripEl.replaceChildren();
              warnStripEl.hidden = true;
            }
          }
        } else if (warnStripEl) {
          warnStripEl.hidden = true;
        }
      }

      if (banner) {
        const st = s.autopilot_state || (s.autopilot_result?.stage ? {
          stage: s.autopilot_result.stage,
          message: s.autopilot_result.message || "",
          cad_job_id: s.autopilot_result.cad_job_id || null,
        } : null);
        if (!st || !st.stage || st.stage === "idle") {
          banner.hidden = true;
          return;
        }
        banner.hidden = false;
        const stageBadge = document.getElementById("autopilotStageBadge");
        const stageHeadline = document.getElementById("autopilotStatusHeadline");
        const stageMsg = document.getElementById("autopilotStatusMessage");
        const pillsRow = document.getElementById("autopilotStepPills");
        const btnOpenCad = document.getElementById("btnAutopilotOpenCad");

        const stageMap = {
          nbv_infill: { cls: "b-v", label: "AI Infill", title: "AI Active Vision inspecting mesh…" },
          nbv_rebuilding: { cls: "b-v", label: "Rebuilding", title: "Rebuilding mesh with AI fill views…" },
          cleaning: { cls: "b-a", label: "Cleaning", title: "Cleaning 3D mesh for CAD…" },
          cad_running: { cls: "b-v", label: "AI CAD Running", title: "Converting mesh to parametric CAD…" },
          awaiting_checkpoint: { cls: "b-warn", label: "Approval Needed", title: "Waiting for checkpoint approval…" },
          resuming_checkpoint: { cls: "b-v", label: "Resuming", title: "Checkpoint approved — continuing…" },
          ready_for_inspection: { cls: "b-pass", label: "Ready", title: "Ready for your inspection ✓" },
          needs_attention: { cls: "b-fail", label: "Needs Attention", title: "Autopilot needs attention" },
        };
        const info = stageMap[st.stage] || { cls: "b-a", label: "Autopilot", title: "Zero-Touch Autopilot" };
        if (stageBadge) {
          stageBadge.className = `badge ${info.cls}`;
          stageBadge.textContent = info.label;
        }
        if (stageHeadline) stageHeadline.textContent = info.title;
        if (stageMsg) stageMsg.textContent = String(st.message || "");
        if (btnOpenCad) {
          const cid = st.cad_job_id || s.autopilot_result?.cad_job_id;
          btnOpenCad.hidden = !cid;
          btnOpenCad.dataset.jobId = cid ? String(cid) : "";
        }
        if (pillsRow) {
          const order = ["nbv_infill", "nbv_rebuilding", "cleaning", "cad_running", "ready_for_inspection"];
          const labels = ["AI Infill", "Rebuild", "Clean", "AI CAD", "Ready"];
          const curIdx = order.indexOf(st.stage);
          const els = labels.map((lbl, idx) => {
            const sp = document.createElement("span");
            const done = st.stage === "ready_for_inspection" || (curIdx >= 0 && idx < curIdx);
            const cur = idx === curIdx && st.stage !== "ready_for_inspection";
            sp.className = `badge ${done ? "b-pass" : (cur ? "b-a" : "b-muted")}`;
            sp.textContent = lbl;
            return sp;
          });
          pillsRow.replaceChildren(...els);
        }
      }
    }

    let persistAutopilotSeq = 0;

    async function persistAutopilotSettings(extraPatch = {}) {
      if (!currentSession?.id) return false;
      const patch = extraPatch && typeof extraPatch === "object" ? extraPatch : {};
      const ctxRes = typeof collectCadContext === "function" ? collectCadContext() : { ok: true, cadContext: undefined };
      const existingAp = currentSession.auto_pipeline || {};
      const scanPhotoCountRaw = Number(existingAp.cad_scan_photo_count || studioDefaults.default_cad_scan_photo_count || 8);
      const scanPhotoCount = Math.max(4, Math.min(16, Math.round(Number.isFinite(scanPhotoCountRaw) ? scanPhotoCountRaw : 8)));
      const cadContextVal = patch.cad_context !== undefined
        ? patch.cad_context
        : (ctxRes.ok ? (ctxRes.cadContext || null) : (existingAp.cad_context ?? null));
      const preflightConfirmedAt = patch.preflight_confirmed_at !== undefined
        ? patch.preflight_confirmed_at
        : (existingAp.preflight_confirmed_at ?? null);

      const payload = {
        auto_pipeline: {
          ...existingAp,
          enabled: patch.enabled !== undefined ? Boolean(patch.enabled) : Boolean(document.getElementById("chkAutopilotEnabled")?.checked),
          ai_prescan_setup: patch.ai_prescan_setup !== undefined
            ? Boolean(patch.ai_prescan_setup)
            : Boolean(document.getElementById("s1AiPrescanSetup")?.checked ?? existingAp.ai_prescan_setup),
          ai_nbv_infill: patch.ai_nbv_infill !== undefined ? Boolean(patch.ai_nbv_infill) : Boolean(document.getElementById("chkAutopilotNbv")?.checked),
          nbv_max_views: Number(document.getElementById("autopilotNbvViews")?.value) || 6,
          clean_mesh: patch.clean_mesh !== undefined ? Boolean(patch.clean_mesh) : document.getElementById("chkAutopilotClean")?.checked !== false,
          auto_cad: patch.auto_cad !== undefined ? Boolean(patch.auto_cad) : Boolean(document.getElementById("chkAutopilotCad")?.checked),
          quiet_until_final: Boolean(document.getElementById("chkAutopilotQuiet")?.checked),
          scan_recipe: patch.scan_recipe || document.getElementById("autoScanRecipe")?.value || "high",
          recon_detail: document.getElementById("reconDetail")?.value || "full",
          recon_max_polys: getSelectedReconMaxPolys(),
          material: patch.material || document.getElementById("cadMaterial")?.value || studioDefaults.default_material,
          filament_slot: patch.filament_slot !== undefined
            ? String(patch.filament_slot || "").trim()
            : String(existingAp.filament_slot || "").trim(),
          multi_material: {
            ...existingAp.multi_material,
            support: normalizeSupportMaterial(patch.support_material ?? existingAp.multi_material?.support),
          },
          checkpoints: normalizeCheckpoints(patch.checkpoints ?? existingAp.checkpoints),
          ...(() => {
            const effOv = patch.pipeline_overrides !== undefined
              ? normalizePipelineOverrides(patch.pipeline_overrides, patch.skip_auto_pipelines)
              : (patch.skip_auto_pipelines !== undefined
                  ? normalizePipelineOverrides(
                      { ...(existingAp.pipeline_overrides || {}), mode: patch.skip_auto_pipelines ? "none" : (existingAp.pipeline_overrides?.mode === "none" ? "auto" : (existingAp.pipeline_overrides?.mode || "auto")) },
                      Boolean(patch.skip_auto_pipelines)
                    )
                  : normalizePipelineOverrides(existingAp.pipeline_overrides, existingAp.skip_auto_pipelines));
            return {
              skip_auto_pipelines: effOv.mode === "none",
              pipeline_overrides: effOv,
            };
          })(),
          notes: patch.notes !== undefined ? String(patch.notes) : projectNotesValue(),
          manual_shots_per_ring: patch.manual_shots_per_ring !== undefined
            ? Number(patch.manual_shots_per_ring)
            : (Number(document.getElementById("manualArmShotsSelect")?.value) || 18),
          cad_goal: patch.cad_goal || cadContextGoal || studioDefaults.default_cad_goal,
          cad_include_scan_photos: patch.cad_include_scan_photos !== undefined
            ? Boolean(patch.cad_include_scan_photos)
            : true,
          cad_scan_photo_count: patch.cad_scan_photo_count !== undefined
            ? Math.max(4, Math.min(16, Math.round(Number(patch.cad_scan_photo_count) || 8)))
            : scanPhotoCount,
          cad_require_review: patch.cad_require_review !== undefined
            ? Boolean(patch.cad_require_review)
            : Boolean(document.getElementById("cadRequireReview")?.checked ?? true),
          cad_context: cadContextVal,
          cad_ai_provider: patch.cad_ai_provider !== undefined
            ? String(patch.cad_ai_provider || "").trim()
            : String(existingAp.cad_ai_provider || "").trim(),
          cad_model: patch.cad_model !== undefined
            ? String(patch.cad_model || "").trim()
            : String(existingAp.cad_model || "").trim(),
          preflight_confirmed_at: preflightConfirmedAt,
        },
        surface_mode: patch.surface_mode || activeSurfaceMode || "standard",
        capture_profile: patch.capture_profile || activeCaptureProfile || "standard_rear_1x",
      };
      if (typeof patch.name === "string" && patch.name.trim() && patch.name.trim() !== currentSession.name) {
        payload.name = patch.name.trim();
      }
      if (typeof patch.mat_preset === "string" && patch.mat_preset) payload.mat_preset = patch.mat_preset;
      const reqSeq = ++persistAutopilotSeq;
      try {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/settings`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Autopilot settings not saved", typeof err.detail === "string" ? err.detail : `HTTP ${res.status}`, "error");
          return false;
        }
        const updated = await res.json();
        if (reqSeq !== persistAutopilotSeq) return true;
        currentSession = updated;
        if (updated.surface_mode) activeSurfaceMode = updated.surface_mode;
        if (updated.auto_pipeline?.scan_recipe) {
          const recipeEl = document.getElementById("autoScanRecipe");
          if (recipeEl && recipeEl.value !== updated.auto_pipeline.scan_recipe) {
            recipeEl.value = updated.auto_pipeline.scan_recipe;
          }
        }
        if (updated.name) {
          const topName = document.getElementById("studioTopProjectName");
          if (topName) topName.textContent = updated.name;
          document.getElementById("activeSessionTitle").textContent = updated.name;
          document.getElementById("navProjectName").textContent = updated.name;
          if (payload.name) {
            document.getElementById("cadPartName").value = updated.name;
            if (typeof fetchProjects === "function") void fetchProjects();
          }
        }
        renderAutopilotUI(updated);
        renderWorkflowCheckpointsUI(updated);
        renderPrescanSetupUI(updated);
        syncStudioShellState();
        syncSaveAsDefaultButton();
        if (payload.auto_pipeline.enabled && !activeVisionStatus) {
          fetchActiveVisionStatus(currentSession.id);
        }
        return true;
      } catch (err) {
        if (err instanceof ProjectChanged) return false;
        showToast("Autopilot settings not saved", String(err?.message || err), "error");
        return false;
      }
    }

    let dismissedFlipRecKey = null;

    function renderAiFlipRequestBanner(req) {
      const banner = document.getElementById("aiFlipRequestBanner");
      if (!banner) return;
      const show = Boolean(req && typeof req === "object" && req.status === "pending");
      banner.hidden = !show;
      if (!show) return;
      const reasonEl = document.getElementById("aiFlipRequestReason");
      const orientEl = document.getElementById("aiFlipRequestOrientation");
      const featsEl = document.getElementById("aiFlipRequestFeatures");
      if (reasonEl) reasonEl.textContent = String(req.reason || "Please flip the part over so the agent can verify occluded features.");
      if (orientEl) orientEl.textContent = req.target_orientation ? `Suggested orientation: ${String(req.target_orientation)}` : "";
      if (featsEl) {
        const chips = (Array.isArray(req.missing_features) ? req.missing_features : [])
          .filter((f) => typeof f === "string" && f.trim())
          .slice(0, 12)
          .map((label) => {
            const sp = document.createElement("span");
            sp.className = "ai-rig-chip";
            sp.textContent = label;
            return sp;
          });
        featsEl.replaceChildren(...chips);
      }
    }

    function renderFlipWorkflowUI(s) {
      const recBanner = document.getElementById("flipRecommendBanner");
      const activeBanner = document.getElementById("flipPassActiveBanner");
      const metFlipBtn = document.getElementById("btnMetrologyFlipScan");
      const stepFlipBtn = document.getElementById("btnSameProjectFlipScan");
      renderAiFlipRequestBanner(s?.part_flip_request || null);
      if (!s) {
        if (recBanner) recBanner.hidden = true;
        if (activeBanner) activeBanner.hidden = true;
        if (metFlipBtn) metFlipBtn.hidden = true;
        if (stepFlipBtn) stepFlipBtn.disabled = true;
        return;
      }

      const hasPass1Stl = Boolean(s.metrology?.outputs?.stl || s.metrology?.dimensions_mm);
      const passState = formatFlipPassBannerState(s);
      if (metFlipBtn) {
        metFlipBtn.hidden = !(hasPass1Stl && !s.dual_pass_stitch && !passState.visible);
      }
      if (stepFlipBtn) {
        stepFlipBtn.disabled = !hasPass1Stl;
      }

      if (recBanner) {
        const adv = shouldShowFlipRecommendation(s, { dismissedKey: dismissedFlipRecKey });
        recBanner.hidden = !adv.show;
        if (adv.show && adv.rec) {
          recBanner.dataset.recKey = adv.key;
          const badge = document.getElementById("flipRecBadge");
          const headline = document.getElementById("flipRecHeadline");
          const summary = document.getElementById("flipRecSummary");
          const reasonsRow = document.getElementById("flipRecReasons");
          const orient = document.getElementById("flipRecOrient");
          if (badge) {
            const strong = adv.rec.severity === "strong";
            badge.className = `badge ${strong ? "b-fail" : "b-warn"}`;
            badge.textContent = strong ? "Flip Strongly Recommended" : "Flip Recommended";
          }
          if (headline) headline.textContent = adv.rec.headline || "Flip & rescan recommended";
          if (summary) summary.textContent = adv.rec.summary || "";
          if (reasonsRow) {
            const pills = (Array.isArray(adv.rec.reasons) ? adv.rec.reasons : []).map(r => {
              const span = document.createElement("span");
              span.className = "badge b-muted";
              span.textContent = String(r?.label || r?.code || "");
              if (r?.detail) span.title = String(r.detail);
              return span;
            });
            reasonsRow.replaceChildren(...pills);
          }
          if (orient) {
            orient.textContent = adv.rec.suggested_orientation ? `Suggested flip: ${adv.rec.suggested_orientation}` : "";
          }
        }
      }

      if (activeBanner) {
        activeBanner.hidden = !passState.visible;
        if (passState.visible) {
          const stBadge = document.getElementById("flipPassStatusBadge");
          const stHeadline = document.getElementById("flipPassHeadline");
          const stCounts = document.getElementById("flipPassCounts");
          const stDetail = document.getElementById("flipPassDetail");
          const stErr = document.getElementById("flipPassError");
          const btnAuto = document.getElementById("btnFlipPassAutoScan");
          const btnBuild = document.getElementById("btnFlipPassBuildStitch");
          const btnStitch = document.getElementById("btnFlipPassStitchNow");
          const btnRescan = document.getElementById("btnFlipPassRescan");
          const chkAuto = document.getElementById("chkFlipAutoStitch");
          const selMerge = document.getElementById("flipPassMergeMode");
          const btnCancel = document.getElementById("btnFlipPassCancel");
          const btnDiscard = document.getElementById("btnFlipPassDiscard");
          const busy = passState.status === "reconstructing" || passState.status === "stitching";
          if (stBadge) {
            const clsMap = {
              ready_to_capture: "b-a",
              capturing: "b-a",
              reconstructing: "b-v",
              stitching: "b-v",
              ready_to_stitch: "b-pass",
              failed: "b-fail",
              paused: "b-warn",
            };
            const labelMap = {
              ready_to_capture: "Side 2 Ready",
              capturing: "Capturing Side 2",
              reconstructing: "Building Side 2",
              stitching: "Stitching 360°",
              ready_to_stitch: "Ready to Stitch",
              failed: "Needs Retry",
              paused: "Side 2 Paused",
            };
            stBadge.className = `badge ${clsMap[passState.status] || "b-a"}`;
            stBadge.textContent = labelMap[passState.status] || "Side 2 Active";
          }
          if (stHeadline) stHeadline.textContent = passState.headline;
          if (stCounts) stCounts.textContent = `Side 1: ${passState.pass1Count} · Side 2: ${passState.pass2Count} (${passState.pass2Usable} usable)`;
          if (stDetail) stDetail.textContent = passState.detail;
          if (stErr) {
            const errTxt = passState.status === "failed" ? String(s.flip_pass?.error || "") : "";
            stErr.textContent = errTxt;
            stErr.hidden = !errTxt;
          }
          if (btnAuto) btnAuto.disabled = busy || autoScanRunning || lastAutoScanStatus === "waiting_for_arm";
          if (btnBuild) {
            btnBuild.disabled = !passState.canBuildPass2;
            btnBuild.textContent = (chkAuto?.checked ?? s.flip_pass?.auto_stitch ?? true)
              ? "🧩 Build & Stitch Side 2"
              : "🧩 Build Side 2 Model";
          }
          if (btnStitch) {
            btnStitch.hidden = !passState.canStitchNow;
            btnStitch.disabled = busy;
          }
          if (btnRescan) {
            btnRescan.hidden = !(passState.pass2Count > 0 || s.flip_pass?.pass2_stl);
            btnRescan.disabled = busy;
          }
          if (chkAuto && s.flip_pass && typeof s.flip_pass.auto_stitch === "boolean" && !chkAuto.dataset.userEdited) {
            chkAuto.checked = s.flip_pass.auto_stitch;
          }
          if (selMerge && s.flip_pass?.merge_mode && !selMerge.dataset.userEdited) {
            selMerge.value = s.flip_pass.merge_mode;
          }
          if (btnCancel) {
            btnCancel.hidden = Number(s.active_scan_pass || 1) !== 2;
            btnCancel.disabled = busy;
          }
          if (btnDiscard) btnDiscard.disabled = busy;
        }
      }
    }


    function renderProTools(s) {
      const lp = s.lens_profile;
      const lpBadge = document.getElementById("lensProfileBadge");
      const lpText = document.getElementById("lensStatusText");
      if (lp) {
        lpBadge.className = "badge b-pass";
        lpBadge.textContent = `RMS ${lp.rms_reproj_px} px`;
        lpText.textContent = `Active profile: ${lp.profile_name} (${lp.frames_used} frames · fx=${lp.fx}, fy=${lp.fy}). Applied automatically on build.`;
      } else {
        lpBadge.className = "badge b-warn";
        lpBadge.textContent = "Uncalibrated";
        lpText.textContent = "Solves exact camera intrinsics + k1/k2 distortion from mat shots, and fuses macro focus stacks.";
      }

      const ps = s.photometric_stereo;
      const psBox = document.getElementById("psOutputsBox");
      if (ps && ps.urls) {
        psBox.innerHTML =
          `Solved (${ps.lights_used} LEDs · resid ${ps.mean_lambertian_residual}): ` +
          `<a href="${escHtml(ps.urls.normals)}" target="_blank" style="color:var(--cyan);">Normal Map</a> · ` +
          `<a href="${escHtml(ps.urls.albedo)}" target="_blank" style="color:var(--green);">Diffuse Albedo</a> · ` +
          `<a href="${escHtml(ps.urls.relief)}" target="_blank" style="color:var(--amber);">Relief PNG</a>`;
      } else {
        psBox.textContent = "Recovers sub-0.1 mm embossed text, parting lines, and glare-free diffuse albedo from 4 LED frames.";
      }

      const cc = s.cad_cleanup;
      const ccSum = document.getElementById("cadCleanSummary");
      if (cc) {
        ccSum.textContent =
          `Cleaned! ${cc.planes_snapped?.length || 0} planes snapped · ${cc.holes_rebored || 0} metric holes re-bored · ` +
          `Vol Δ ${cc.volume_change_pct ?? 0}% · ${cc.is_watertight ? "Watertight" : "Open"}`;
        const url = cc.download_url || `/api/sessions/${encodeURIComponent(s.id)}/artifacts/print_ready_cad_mm.stl`;
        document.getElementById("dlCadCleanStl").href = url;
        document.getElementById("cadCleanLinks").style.display = "flex";
      } else {
        ccSum.textContent = "Volume-preserving Taubin denoising, orthogonal plane snapping, and automatic M2–M8 screw-hole re-boring.";
        document.getElementById("cadCleanLinks").style.display = "none";
      }

      const st = s.dual_pass_stitch;
      const stSum = document.getElementById("stitchSummary");
      if (st) {
        const { text, warning } = stitchSummary(st);
        const warnEl = document.createElement("div");
        warnEl.className = "stitch-warning";
        warnEl.textContent = warning;
        stSum.replaceChildren(text, ...(warning ? [warnEl] : []));
        const url = st.download_url || `/api/sessions/${encodeURIComponent(s.id)}/artifacts/stitched_full_360_mm.stl`;
        document.getElementById("dlStitchedStl").href = url;
        document.getElementById("stitchLinks").style.display = "flex";
      } else {
        stSum.textContent = "Scan the part upside-down in a second project, then join both halves into one 360° model.";
        document.getElementById("stitchLinks").style.display = "none";
      }
      if (typeof dualPassFlow !== "undefined" && dualPassFlow) {
        dualPassFlow.syncFromSession(s, flipProjectObj);
      }
    }

    function formatDurationSec(sec) {
      const s = Math.max(0, Math.round(Number(sec) || 0));
      if (s < 60) return `${s}s`;
      const m = Math.floor(s / 60);
      const rem = s % 60;
      return `${m}m ${rem}s`;
    }

    function stopReconElapsedTimer() {
      if (reconJobState.timer) {
        clearInterval(reconJobState.timer);
        reconJobState.timer = null;
      }
    }

    function resetReconMonitor() {
      stopReconElapsedTimer();
      reconJobState.sessionId = currentSession?.id || null;
      reconJobState.startedAtMs = null;
      reconJobState.maxProgressPct = 0;
      reconJobState.status = "idle";
      document.getElementById("reconStatus").style.display = "none";
      document.getElementById("reconRecoveryBox").style.display = "none";
      document.getElementById("reconBgBanner")?.classList.remove("show");
      document.getElementById("reconDoneBanner")?.classList.remove("show");
      document.getElementById("btnCancelRecon").style.display = "none";
      document.getElementById("btnReconstruct").disabled = false;
      const tag = document.getElementById("reconStatusTag");
      tag.textContent = "Idle";
      tag.className = "badge b-muted";
    }

    function updateReconElapsedText() {
      const el = document.getElementById("reconElapsedText");
      if (!el || !reconJobState.startedAtMs) return;
      const elapsed = Math.max(0, Math.round((Date.now() - reconJobState.startedAtMs) / 1000));
      el.textContent = `Elapsed: ${formatDurationSec(elapsed)}`;
    }

    function parseStartedAtMs(raw) {
      if (raw == null || raw === "") return NaN;
      if (typeof raw === "number") {
        return Number.isFinite(raw) ? (raw < 1e12 ? raw * 1000 : raw) : NaN;
      }
      const s = String(raw).trim();
      if (!s) return NaN;
      if (/^\d+(\.\d+)?$/.test(s)) {
        const num = Number(s);
        return Number.isFinite(num) ? (num < 1e12 ? num * 1000 : num) : NaN;
      }
      return Date.parse(s);
    }

    function renderJob(job) {
      if (!job) {
        resetReconMonitor();
        syncClearAllFrames();
        return;
      }
      const status = String(job.status || "idle").toLowerCase();
      const prevStatus = reconJobState.status;
      const running = status === "running";
      const sid = currentSession?.id || null;
      const rawPct = Math.max(0, Math.min(100, Math.round((Number(job.progress) || 0) * 100)));
      const rawElapsed = job.elapsed_s ?? job.elapsed_seconds;
      const serverElapsed = rawElapsed != null ? Number(rawElapsed) : NaN;
      const parsedStart = parseStartedAtMs(job.started_at);

      let pct = rawPct;
      if (running) {
        const sameActiveRun = reconJobState.sessionId === sid && reconJobState.status === "running";
        if (!sameActiveRun) {
          reconJobState.sessionId = sid;
          reconJobState.maxProgressPct = rawPct;
          reconJobState.startedAtMs = Number.isFinite(parsedStart)
            ? parsedStart
            : (Date.now() - (Number.isFinite(serverElapsed) ? serverElapsed * 1000 : 0));
        } else {
          reconJobState.maxProgressPct = Math.max(reconJobState.maxProgressPct, rawPct);
        }
        reconJobState.status = "running";
        pct = reconJobState.maxProgressPct;
        if (!reconJobState.timer) {
          reconJobState.timer = setInterval(updateReconElapsedText, 1000);
        }
      } else {
        stopReconElapsedTimer();
        reconJobState.sessionId = sid;
        reconJobState.status = status;
        pct = status === "completed" ? 100 : rawPct;
        reconJobState.maxProgressPct = pct;
      }

      progressFill.style.width = `${pct}%`;
      if (job.log && job.log.length) {
        reconLog.textContent = job.log.slice(-14).join("\n");
        reconLog.scrollTop = reconLog.scrollHeight;
      }

      const isUncalibrated = Boolean(currentSession?.metrology && currentSession.metrology.calibrated === false);
      const doneText = isUncalibrated ? "Handheld STL Ready (Set 1 Dimension)" : "Calibrated STL Ready ✓";
      const stageMap = {
        staging: "Staging 48MP Frames…",
        photogrammetry: "Building 3D Mesh (RealityKit GPU)…",
        colmap: "Reconstructing 3D Mesh (COLMAP)…",
        metrology: "Calibrating Millimeter Scale…",
        done: doneText,
        cancelled: "Build Cancelled",
        error: "Build Failed",
      };
      const stageLabel = (job.stage === "staging" && job.stage_detail)
        ? String(job.stage_detail)
        : (stageMap[job.stage] || (status === "completed" ? doneText : status === "cancelled" ? "Build Cancelled" : status === "failed" ? "Build Failed" : "Processing…"));

      const statusBox = document.getElementById("reconStatus");
      if (running || status === "completed" || status === "failed" || status === "cancelled") {
        statusBox.style.display = "flex";
        document.getElementById("reconStageText").textContent = stageLabel;
        document.getElementById("reconStageText").style.color = (status === "failed") ? "#fca5a5" : (status === "cancelled" ? "#fbbf24" : (status === "completed" ? "#34d399" : "var(--cyan)"));
        document.getElementById("reconPctText").textContent = `${pct}%`;
        if (running) {
          updateReconElapsedText();
        } else if (rawElapsed != null && Number.isFinite(serverElapsed)) {
          document.getElementById("reconElapsedText").textContent = `Elapsed: ${formatDurationSec(serverElapsed)}`;
        } else if (Number.isFinite(parsedStart)) {
          const fallbackElapsed = Math.max(0, Math.round((Date.now() - parsedStart) / 1000));
          document.getElementById("reconElapsedText").textContent = `Elapsed: ${formatDurationSec(fallbackElapsed)}`;
        } else if (reconJobState.startedAtMs) {
          updateReconElapsedText();
        }
        const etaEl = document.getElementById("reconEtaText");
        if (running && job.eta_seconds != null && Number.isFinite(Number(job.eta_seconds))) {
          etaEl.textContent = `ETA: ~${formatDurationSec(Math.max(0, Math.round(Number(job.eta_seconds))))}`;
        } else {
          etaEl.textContent = "";
        }
      } else {
        statusBox.style.display = "none";
      }

      const recBox = document.getElementById("reconRecoveryBox");
      if (status === "failed" || status === "cancelled") {
        recBox.style.display = "flex";
        document.getElementById("reconErrorText").textContent =
          job.error || (status === "cancelled" ? "3D build was cancelled." : "3D reconstruction failed.");
        document.getElementById("reconRecoveryHint").textContent =
          job.recovery_hint || "Try Balanced (Medium) detail, clean blurry frames, or add more multi-angle overlap shots.";
      } else {
        recBox.style.display = "none";
      }

      document.getElementById("btnReconstruct").disabled = running;
      const bgBanner = document.getElementById("reconBgBanner");
      if (bgBanner) bgBanner.classList.toggle("show", running);
      if (running) {
        document.getElementById("reconDoneBanner")?.classList.remove("show");
        syncBrowserNotificationControls();
      }
      const cancelBtn = document.getElementById("btnCancelRecon");
      cancelBtn.style.display = running ? "inline-flex" : "none";
      if (!running) {
        cancelBtn.disabled = false;
        cancelBtn.textContent = "Cancel Build";
      }

      const tag = document.getElementById("reconStatusTag");
      tag.textContent = status.toUpperCase();
      tag.className = "badge " + (running ? "b-a" : status === "completed" ? "b-pass" : status === "cancelled" ? "b-warn" : status === "failed" ? "b-reject" : "b-muted");
      syncClearAllFrames();

      if (prevStatus === "running" && status === "failed") {
        notifyReconOutcome("failed", job, null, sid);
      }
      syncStudioShellState();
    }

    /** Rebuilding or rescaling a scan makes Studio drop everything derived from the old mesh. */
    function showNewMetrology(metrology, { crossFadeMs = 0, keepView = false } = {}) {
      Object.assign(currentSession, { metrology, cad_rebuild: null, cad_cleanup: null, dual_pass_stitch: null });
      renderMetrology(metrology, currentSession.id, true, { crossFadeMs, keepView });
      refreshPrintChoice();
    }

    function renderMetrology(m, sid, forceViewerReload = false, { crossFadeMs = 0, keepView = false } = {}) {
      const box = document.getElementById("metrologyBox");
      box.style.display = "flex";
      const badge = document.getElementById("metCalBadge");
      const isCalibrated = Boolean(m.calibrated);
      const isImportedMesh = usesNativeUnits(m);
      syncScanCardHeadings(!isCalibrated && !isImportedMesh);
      const isUnverifiedHyperMesh = (m.calibration_method === "hypermesh_already_calibrated_mm" && !isCalibrated);
      if (isCalibrated) {
        badge.textContent = m.calibration_method === "handheld_known_dimension"
          ? "CALIBRATED (1-Dim Snap)"
          : `CALIBRATED (${m.markers_detected_on_mesh}/${m.markers_total} mk)`;
      } else if (isUnverifiedHyperMesh) {
        badge.textContent = "Scale Not Verified";
      } else if (isImportedMesh) {
        badge.textContent = m.auto_scaled_from_meters ? "IMPORTED (m→mm)" : "IMPORTED (Verify Scale)";
      } else {
        badge.textContent = "UNCALIBRATED";
      }
      badge.className = "badge " + (isCalibrated ? "b-pass" : "b-warn");

      const metWarnBox = document.getElementById("metWarningBox");
      if (metWarnBox) {
        const warns = [];
        if (m.calibration_warning) warns.push(m.calibration_warning);
        if (currentSession?.dual_pass_stitch?.fit_warning && Array.isArray(currentSession.dual_pass_stitch.warnings)) {
          warns.push(...currentSession.dual_pass_stitch.warnings);
        }
        if (warns.length) {
          metWarnBox.textContent = "⚠ " + warns.join(" · ");
          metWarnBox.style.display = "block";
        } else {
          metWarnBox.style.display = "none";
        }
      }

      const rescaleCard = document.getElementById("uncalibratedRescaleCard");
      const rescaleBadge = document.getElementById("rescaleCardBadge");
      const btnJumpRescale = document.getElementById("btnJumpToRescale");
      if (rescaleCard) {
        rescaleCard.classList.toggle("show", !isCalibrated);
        if (rescaleBadge) {
          rescaleBadge.textContent = isImportedMesh ? "Imported Mesh (Native Units)" : "Uncalibrated Handheld Scan";
        }
        if (!isCalibrated && m.dimensions_mm) {
          const hint = document.getElementById("rescaleHintText");
          if (hint) {
            hint.textContent = isImportedMesh
              ? `Imported mesh dimensions: ${m.dimensions_mm.x} × ${m.dimensions_mm.y} × ${m.dimensions_mm.z} mm${m.auto_scaled_from_meters ? " (auto-converted from meters)" : ""}. Verify against a ruler or enter 1 known dimension below if rescaling is needed.`
              : `Current unscaled size: ${m.dimensions_mm.x} × ${m.dimensions_mm.y} × ${m.dimensions_mm.z} mm. Measure one real dimension with a ruler or caliper to snap exact 1:1 mm scale.`;
          }
        }
      }
      if (btnJumpRescale) btnJumpRescale.style.display = isCalibrated ? "none" : "inline-flex";

      const triCount = m.triangle_count ?? m.faces;
      const isWatertight = Boolean(m.is_watertight ?? m.watertight);
      document.getElementById("metDims").textContent = `${m.dimensions_mm.x} × ${m.dimensions_mm.y} × ${m.dimensions_mm.z} mm`;
      document.getElementById("metRms").textContent = m.rms_error_mm != null
        ? `±${m.rms_error_mm} mm`
        : (isUnverifiedHyperMesh ? "Unverified" : "N/A");
      document.getElementById("metTris").textContent = Number.isFinite(Number(triCount)) ? Number(triCount).toLocaleString() : "--";
      document.getElementById("metVol").textContent = `${isWatertight ? "Solid" : "Open"} · ${m.volume_cm3 != null ? m.volume_cm3 + " cm³" : "--"}`;

      const scan = scanModel({ id: sid, metrology: m });
      const dlStl = document.getElementById("dlStl");
      dlStl.href = scan.url;
      dlStl.textContent = (isCalibrated || isImportedMesh) ? "Download STL (mm)" : "Download STL (Unscaled)";
      const dlObj = document.getElementById("dlObj");
      if (dlObj) {
        if (m.outputs?.obj) {
          dlObj.href = `/api/sessions/${encodeURIComponent(sid)}/artifacts/calibrated_part_mm.obj`;
          dlObj.style.display = "inline-flex";
        } else {
          dlObj.style.display = "none";
        }
      }
      const dlUsdz = document.getElementById("dlUsdz");
      if (m.outputs?.usdz) {
        dlUsdz.href = `/api/sessions/${encodeURIComponent(sid)}/artifacts/preview_model.usdz`;
        dlUsdz.style.display = "inline-flex";
      } else {
        dlUsdz.style.display = "none";
      }
      const zipUrl = `/api/sessions/${encodeURIComponent(sid)}/export-zip`;
      const dlProjectZip = document.getElementById("dlProjectZip");
      if (dlProjectZip) dlProjectZip.href = zipUrl;
      const btnProjectZipHero = document.getElementById("btnDownloadProjectZip");
      if (btnProjectZipHero) {
        btnProjectZipHero.href = zipUrl;
        btnProjectZipHero.hidden = false;
      }
      document.getElementById("viewerDimsHud").textContent = scan.label;
      lastMetrologyDims = scan.dims;
      if (m.printer_fit && activePrinterId === m.printer_fit.printer_id) {
        renderPrinterFit(m.printer_fit);
      } else {
        checkPrinterFitForActivePart();
      }

      if (m.outputs?.ortho_debug_png) {
        const dbgUrl = cacheBustUrl(`/api/sessions/${encodeURIComponent(sid)}/artifacts/ortho_metrology_debug.png`);
        document.getElementById("orthoDebugImg").src = dbgUrl;
        document.getElementById("orthoDebugLink").href = dbgUrl;
        document.getElementById("orthoDebugLink").style.display = "block";
      } else {
        document.getElementById("orthoDebugLink").style.display = "none";
      }
      showScanModel(scan, { force: forceViewerReload, keepView, crossFadeMs });
      syncCadViewportFromSession(currentSession, forceViewerReload);
      if (currentSession) renderFlipWorkflowUI(currentSession);
    }

    let rigArmMode = (localStorage.getItem("orbitscan_rig_arm_mode") === "manual") ? "manual" : "auto";
    let lastAutoScanState = null;

    function isManualArmMode() {
      if (lastAutoScanState && (lastAutoScanState.status === "running" || lastAutoScanState.status === "waiting_for_arm")) {
        return Boolean(lastAutoScanState.manual_arm);
      }
      return rigArmMode === "manual";
    }

    function manualArmGuidanceText(ringIdx, nextSuggestedDeg) {
      const r = Number(ringIdx) || 1;
      if (nextSuggestedDeg != null && Number.isFinite(Number(nextSuggestedDeg))) {
        return `Move the arm to ~${Math.round(Number(nextSuggestedDeg))}°, then start Ring ${r + 1}.`;
      }
      if (r === 1) return "Move the arm to a mid-low angle (around 30°), then start Ring 2.";
      if (r === 2) return "Move the arm to a mid-high angle (around 46°), then start Ring 3.";
      if (r === 3) return "Move the arm to a high angle (around 62°), then start Ring 4 — or finish now.";
      return "Adjust the arm for another angle if needed, or finish your scan.";
    }

    function syncRigArmModeControls() {
      const manual = isManualArmMode();
      const locked = Boolean(
        lastAutoScanState && (lastAutoScanState.status === "running" || lastAutoScanState.status === "waiting_for_arm")
      );
      const grp = document.getElementById("rigArmModeGroup");
      if (grp) {
        grp.querySelectorAll("button[data-mode]").forEach((btn) => {
          const active = btn.dataset.mode === (manual ? "manual" : "auto");
          btn.setAttribute("aria-checked", active ? "true" : "false");
          btn.disabled = locked;
        });
      }
      const helper = document.getElementById("manualArmHelper");
      if (helper) helper.style.display = manual ? "block" : "none";
      const recipeEl = document.getElementById("autoScanRecipe");
      if (recipeEl) recipeEl.style.display = manual ? "none" : "block";
      const shotsEl = document.getElementById("manualArmShotsSelect");
      if (shotsEl) shotsEl.style.display = manual ? "block" : "none";
      studioShellRef?.syncStage1Panel?.();
    }

    function setRigArmMode(mode) {
      rigArmMode = mode === "manual" ? "manual" : "auto";
      localStorage.setItem("orbitscan_rig_arm_mode", rigArmMode);
      renderRigState(lastRigSnapshot, lastAutoScanState);
    }

    window.addEventListener("storage", (e) => {
      if (e.key === "orbitscan_rig_arm_mode") {
        rigArmMode = e.newValue === "manual" ? "manual" : "auto";
        renderRigState(lastRigSnapshot, lastAutoScanState);
      }
    });

    function syncScanViewportRigOverlay(rig, autoScan, poseOverride = null) {
      const effRig = rig || lastRigSnapshot || null;
      const effScan = autoScan || lastAutoScanState || null;
      const scanning = Boolean(
        autoScanRunning
        || (effScan && ["running", "waiting_for_arm"].includes(String(effScan.status || "").toLowerCase()))
      );
      const reconRunning = String(currentSession?.reconstruction?.status || "").toLowerCase() === "running";
      const hasScanMesh = Boolean(scanModel(currentSession) || scanViewport?.hasMesh?.());
      const scanComplete = Boolean(
        poseOverride?.scan_complete !== undefined
          ? poseOverride.scan_complete
          : (hasScanMesh && !scanning && !reconRunning)
      );
      const aiActive = isAiRigHardwareActive();
      const ttDeg = poseOverride?.turntable_deg ?? effRig?.turntable_deg ?? 0;
      const armDeg = poseOverride?.arm_deg ?? effRig?.arm_deg ?? 25;
      const matPreset = currentSession?.mat_preset || "standard";
      const rigProfile = effRig?.rig_profile || "";

      if (scanViewport?.setRigPose) {
        scanViewport.setRigPose({
          turntable_deg: Number(ttDeg) || 0,
          arm_deg: Number(armDeg ?? 25),
          mat_preset: matPreset,
          rig_profile: rigProfile,
          connected: Boolean(effRig?.connected),
          busy: Boolean(effRig?.busy),
          ai_active: aiActive,
          scanning,
          scan_complete: scanComplete,
          show_platter: Boolean(hasScanMesh || effRig?.connected || scanning || aiActive),
        });
      }
      if (cadViewport?.setRigPose) {
        const cadModel = currentSession ? currentCadModel(currentSession) : null;
        const hasCad = Boolean(currentSession && (cadModel || cadViewport.hasMesh?.()));
        let cadYawOffsetDeg = 0;
        const cm = cadModel?.scanToCadColMajor;
        if (Array.isArray(cm) && cm.length === 16 && Number.isFinite(cm[0]) && Number.isFinite(cm[1])) {
          cadYawOffsetDeg = (Math.atan2(cm[1], cm[0]) * 180) / Math.PI;
        }
        cadViewport.setRigPose({
          turntable_deg: (Number(ttDeg) || 0) - cadYawOffsetDeg,
          arm_deg: Number(armDeg ?? 25),
          mat_preset: matPreset,
          rig_profile: rigProfile,
          connected: Boolean(effRig?.connected),
          busy: Boolean(effRig?.busy),
          ai_active: aiActive,
          scanning,
          scan_complete: true,
          platter_only: !aiActive,
          show_platter: Boolean(hasCad || aiActive),
        });
      }
      studioShellRef?.syncRigButton?.();
    }

    async function aimRigToCurrentView({ layer = "raw", btnEl = null } = {}) {
      const vp = layer === "raw" ? scanViewport : cadViewport;
      const meshSpace = layer === "raw" ? "scan" : "cad";
      const pose = vp?.getViewPoseStl?.();
      if (!pose || !currentSession?.id) {
        showToast("No 3D view available", "Load a scan or CAD model before aiming the rig.", "info");
        return;
      }
      let cadJobId = null;
      let cadToScan4x4 = null;
      if (meshSpace === "cad") {
        const cad = currentCadModel(currentSession);
        cadJobId = cad?.jobId || null;
        if (Array.isArray(cad?.scanToCadColMajor) && cad.scanToCadColMajor.length === 16) {
          const cm = cad.scanToCadColMajor;
          const rowMajor = [0, 1, 2, 3].map((r) => [0, 1, 2, 3].map((c) => cm[c * 4 + r]));
          const inv = invertRigid4x4(rowMajor);
          if (Array.isArray(inv) && inv.length === 4) {
            cadToScan4x4 = inv;
          }
        }
      }
      const runAim = async () => {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/rig/aim-to-view`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            view_dir_stl: pose.view_dir_stl,
            target_xyz_mm: pose.target_xyz_mm,
            mesh_space: meshSpace,
            cad_job_id: cadJobId,
            cad_to_scan_4x4: cadToScan4x4,
            move: true,
            confirm_hardware: true,
          }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Could not aim rig", typeof err.detail === "string" ? err.detail : `HTTP ${res.status}`, "error");
          return;
        }
        const out = await res.json();
        if (out?.rig) renderRigState(out.rig);
        const hasPhone = (currentSession?.connected_devices || []).some(
          (d) => d && d.connected !== false && d.role !== "studio"
        );
        if (hasPhone && !studioShellRef?.view?.isSwapped?.()) studioShellRef?.setPhonePipOpen?.(true);
        const sv = out?.solved || {};
        const warns = Array.isArray(out?.warnings) ? out.warnings : [];
        const poseTxt = `Turntable ${Number(sv.turntable_deg ?? 0).toFixed(1)}° · Arm ${Number(sv.arm_deg ?? 0).toFixed(1)}° (${sv.pose_source || "nominal"})`;
        const extra = warns.length ? ` — ${warns.join(" ")}` : "";
        if (sv.arm_clamped_reason === "below_min") {
          showToast(
            "Rig matched azimuth (arm clamped to 15°)",
            `Requested ${Number(sv.requested_elevation_deg ?? 0).toFixed(1)}° below arm limit. ${poseTxt}. Flip the part to inspect the underside.`,
            "warn",
            6500
          );
        } else if (sv.arm_clamped_reason === "above_max") {
          showToast(
            "Rig matched azimuth (arm clamped to 65°)",
            `Requested ${Number(sv.requested_elevation_deg ?? 0).toFixed(1)}° above arm limit. ${poseTxt}.${extra}`,
            "warn",
            5500
          );
        } else {
          showToast("Rig matched 3D view", `${poseTxt}${extra}`, warns.length ? "warn" : "ok");
        }
      };
      if (btnEl) {
        await withButtonBusy(btnEl, "Aiming…", runAim);
      } else {
        await runAim();
      }
    }

    function renderRigState(rig, autoScan) {
      if (rig && isStaleRigSnapshot(rig, lastRigSnapshot)) {
        if (autoScan === null || autoScan === undefined) return;
        rig = null;
      }
      // Zero-jank fast path for 15-20 Hz live motion ticks (also deduplicates simultaneous SSE + WS pose frames)
      if (rig && (autoScan === null || autoScan === undefined) && lastRigSnapshot) {
        const prev = lastRigSnapshot;
        if (
          rig !== prev
          && Number.isFinite(Number(rig.status_seq))
          && Number(rig.status_seq) === Number(prev.status_seq)
          && String(rig.status_epoch || "") === String(prev.status_epoch || "")
        ) {
          return;
        }
        const sameDiscreteState = (
          Boolean(rig.connected) === Boolean(prev.connected)
          && Boolean(rig.busy) === Boolean(prev.busy)
          && Boolean(rig.arm_homed) === Boolean(prev.arm_homed)
          && Boolean(rig.is_simulated) === Boolean(prev.is_simulated)
          && Boolean(rig.sweep_active) === Boolean(prev.sweep_active)
          && Boolean(rig.button_pressed) === Boolean(prev.button_pressed)
          && Boolean(rig.elev_dir_invert) === Boolean(prev.elev_dir_invert)
          && String(rig.elev_mode || "") === String(prev.elev_mode || "")
          && String(rig.rig_profile || "") === String(prev.rig_profile || "")
          && String(rig.name || "") === String(prev.name || "")
          && String(rig.last_error || "") === String(prev.last_error || "")
          && Number(rig.led_mask ?? 0) === Number(prev.led_mask ?? 0)
          && Number(rig.elevation_gear_ratio ?? 1) === Number(prev.elevation_gear_ratio ?? 1)
        );
        if (sameDiscreteState) {
          const samePose = (
            Math.abs(Number(rig.turntable_deg ?? 0) - Number(prev.turntable_deg ?? 0)) < 0.01
            && Math.abs(Number(rig.arm_deg ?? 0) - Number(prev.arm_deg ?? 0)) < 0.01
          );
          lastRigSnapshot = rig;
          if (samePose) return;
          syncScanViewportRigOverlay(rig, lastAutoScanState);
          const ttEl = document.getElementById("rigTableDeg");
          if (ttEl) ttEl.textContent = `${Math.round(rig.turntable_deg ?? 0)}°`;
          const armEl = document.getElementById("rigArmDeg");
          if (armEl) armEl.textContent = `${Math.round(rig.arm_deg ?? 25)}°`;
          const chipPose = document.getElementById("aiRigChipPose");
          if (chipPose && !chipPose.hidden && isAiRigHardwareActive()) {
            const modTt = (((Number(rig.turntable_deg ?? 0) % 360) + 360) % 360).toFixed(1);
            chipPose.textContent = `TT ${modTt}° · Arm ${Number(rig.arm_deg ?? 25).toFixed(1)}°`;
          }
          return;
        }
      }

      const badge = document.getElementById("rigBadge");
      const box = document.getElementById("rigControlsBox");
      const navDot = document.getElementById("navRigDot");
      const navLbl = document.getElementById("navRigLabel");
      const physChip = document.getElementById("physicalBtnChip");
      const sideTelRow = document.getElementById("rigTelemetryRow");
      const sideTelTxt = document.getElementById("rigTelemetryText");
      const sideBtnBadge = document.getElementById("rigSideBtnArmed");
      const connStatusBadge = document.getElementById("connRigStatusBadge");
      const connBtnBadge = document.getElementById("connButtonBadge");
      const connDetailLine = document.getElementById("connRigDetailLine");

      if (autoScan !== null && autoScan !== undefined) {
        lastAutoScanState = autoScan;
      }
      const effRig = rig || lastRigSnapshot;
      const effScan = lastAutoScanState;
      const manualMode = isManualArmMode();

      if (rig) {
        lastRigSnapshot = rig;
      }
      if (effRig) {
        syncScanViewportRigOverlay(effRig, effScan);
        const connected = !!effRig.connected;
        const btnReady = connected && (effRig.button_ready !== false);
        const ratio = Number(effRig.elevation_gear_ratio ?? 1.0);
        const elevMode = effRig.elev_mode || (effRig.rig_profile === "xl_450" || ratio >= 2.0 ? "stepper" : "servo");
        const isXl = effRig.rig_profile === "xl_450" || elevMode === "stepper" || ratio >= 2.0;
        const ratioStr = Number.isInteger(ratio) ? `${ratio}:1` : `${ratio.toFixed(2).replace(/0$/, "")}:1`;
        const profText = isXl ? `AutoRig XL · Planetary ${ratioStr}` : `Compact · Servo ${ratioStr}`;
        const armHomed = Boolean(effRig.arm_homed);

        const profBadge = document.getElementById("connRigProfileBadge");
        if (profBadge) {
          profBadge.className = "badge " + (isXl ? "b-b" : "b-a");
          profBadge.textContent = profText;
        }
        const homedBadge = document.getElementById("connArmHomedBadge");
        if (homedBadge) {
          homedBadge.style.display = isXl ? "inline-flex" : "none";
          homedBadge.className = "badge " + (armHomed ? "b-pass" : "b-warn");
          homedBadge.textContent = armHomed ? "Arm Homed ✓" : "Home Required";
        }
        const sideHomedBadge = document.getElementById("rigSideHomedBadge");
        if (sideHomedBadge) {
          sideHomedBadge.style.display = (connected && isXl && !manualMode) ? "inline-flex" : "none";
          sideHomedBadge.className = "badge " + (armHomed ? "b-pass" : "b-warn");
          sideHomedBadge.textContent = armHomed ? "Arm Homed ✓" : "Home Required";
        }
        const needsHome = isXl && !armHomed;
        const sideHomeBanner = document.getElementById("rigHomeRequiredBanner");
        if (sideHomeBanner) sideHomeBanner.style.display = (connected && needsHome && !manualMode) ? "flex" : "none";
        const connHomeBanner = document.getElementById("connHomeArmBanner");
        if (connHomeBanner) connHomeBanner.style.display = needsHome ? "flex" : "none";
        const sliderRow = document.getElementById("armSliderRow");
        if (sliderRow) sliderRow.style.display = manualMode ? "none" : "flex";
        const sliderEl = document.getElementById("armSlider");
        const aiBusy = isAiRigHardwareActive();
        if (sliderEl) {
          sliderEl.disabled = manualMode || needsHome || aiBusy;
          sliderEl.title = aiBusy
            ? "AI Active Vision is controlling the rig — press Emergency Stop to take over"
            : (manualMode
              ? "Manual Arm mode active — move arm by hand between rings"
              : (needsHome ? "Home the planetary stepper arm first before jogging elevation" : "Elevation Arm Pitch"));
        }
        ["btnJogLeft", "btnJogRight"].forEach((id) => {
          const btn = document.getElementById(id);
          if (btn) btn.disabled = aiBusy;
        });
        const jogHomeBtn = document.getElementById("btnJogHome");
        if (jogHomeBtn) {
          jogHomeBtn.disabled = aiBusy;
          jogHomeBtn.className = (needsHome && !manualMode) ? "amber" : "";
          jogHomeBtn.textContent = (needsHome && !manualMode) ? "Home Arm" : "Home";
        }
        document.getElementById("btnRigProfileCompact")?.classList.toggle("active", !isXl);
        document.getElementById("btnRigProfileXl")?.classList.toggle("active", isXl);
        const xlRatioRow = document.getElementById("xlGearRatioRow");
        if (xlRatioRow) xlRatioRow.style.display = isXl ? "flex" : "none";
        const xlDirRow = document.getElementById("xlDirInvertRow");
        if (xlDirRow) xlDirRow.style.display = isXl ? "flex" : "none";
        const chkDir = document.getElementById("chkElevDirInvert");
        if (chkDir) chkDir.checked = Boolean(effRig.elev_dir_invert);
        const xlRatioSel = document.getElementById("xlGearRatioSelect");
        if (xlRatioSel && isXl) {
          selectGearRatio(xlRatioSel, ratio);
        }

        if (connected) {
          const rigDisplayName = (effRig.name || "").trim();
          badge.className = "status-line online";
          badge.textContent = rigDisplayName
            ? `● ${rigDisplayName}`
            : (effRig.is_simulated ? (isXl ? `● Sim (XL ${ratioStr})` : "● Simulated") : `● ${effRig.motor_type || "ESP32"}${isXl ? " XL" : ""}`);
          box.style.display = "flex";
          if (rig) {
            const espDrawer = document.getElementById("esp32Drawer");
            if (espDrawer) espDrawer.open = true;
          }
          document.getElementById("rigTableDeg").textContent = `${Math.round(effRig.turntable_deg ?? 0)}°`;
          document.getElementById("rigArmDeg").textContent = `${Math.round(effRig.arm_deg ?? 25)}°`;
          document.getElementById("armSlider").value = String(Math.round(effRig.arm_deg ?? 25));
          document.getElementById("armSliderVal").textContent = `${Math.round(effRig.arm_deg ?? 25)}°`;

          navDot.className = "svc-dot on";
          navLbl.textContent = rigDisplayName || (effRig.is_simulated ? "Rig (Sim)" : (isXl ? "AutoRig XL" : "Rig Live"));
          physChip.classList.toggle("show", btnReady);

          const telParts = [
            rigDisplayName || null,
            effRig.hostname || effRig.url || (effRig.is_simulated ? "Simulator" : "ESP32"),
            profText,
            effRig.fw_version ? `v${effRig.fw_version}` : null,
            effRig.rssi != null ? `${effRig.rssi} dBm` : null,
            effRig.latency_ms != null ? `${Math.round(effRig.latency_ms)} ms` : null,
          ].filter(Boolean);
          sideTelRow.style.display = "flex";
          sideTelTxt.textContent = telParts.join(" · ");
          sideBtnBadge.style.display = btnReady ? "inline-flex" : "none";
          renderRigScreen(effRig);
          if (effRig.rig_calibration) lastRigCalibration = effRig.rig_calibration;
          updateRigCalibrationPill();
          renderScanPresetBar();

          connStatusBadge.className = "badge b-pass";
          connStatusBadge.textContent = effRig.is_simulated ? "SIMULATED" : "CONNECTED";
          connBtnBadge.className = "badge " + (btnReady ? "b-pass" : "b-muted");
          connBtnBadge.textContent = btnReady ? "GPIO 27 Armed ✓" : "Button Standby";
          connDetailLine.textContent = `Connected: ${telParts.join(" · ")} · Turntable ${Math.round(effRig.turntable_deg ?? 0)}° · Arm ${Math.round(effRig.arm_deg ?? 25)}°`;
          const connNameInp = document.getElementById("connRigNameInput");
          if (connNameInp && document.activeElement !== connNameInp) {
            connNameInp.value = rigDisplayName;
          }
          const inlineNameInp = document.getElementById("rigRenameInlineInput");
          if (inlineNameInp && document.activeElement !== inlineNameInp) {
            inlineNameInp.value = rigDisplayName;
          }
        } else {
          badge.className = "status-line";
          badge.textContent = "Offline";
          box.style.display = "none";
          navDot.className = "svc-dot";
          navLbl.textContent = "Connections";
          physChip.classList.remove("show");
          sideTelRow.style.display = "none";
          renderRigScreen(null);
          connStatusBadge.className = "badge b-muted";
          connStatusBadge.textContent = "Rig Offline";
          connBtnBadge.className = "badge b-muted";
          connBtnBadge.textContent = "Button Standby";
          connDetailLine.textContent = "Not connected yet. Auto-discover rigs on your local Wi-Fi or enter an IP / mDNS hostname below.";
        }
      }

      syncRigArmModeControls();

      const prevStatus = lastAutoScanStatus;
      if (autoScan) {
        lastAutoScanStatus = autoScan.status;
      }
      const st = effScan;
      const isRunning = Boolean(st && st.status === "running");
      const isWaiting = Boolean(st && st.status === "waiting_for_arm" && st.manual_arm);
      const isManualScan = Boolean(st && st.manual_arm);
      autoScanRunning = isRunning;
      const flipAutoBtn = document.getElementById("btnFlipPassAutoScan");
      if (flipAutoBtn) {
        const fpSt = String(currentSession?.flip_pass?.status || "").toLowerCase();
        const flipBusy = fpSt === "reconstructing" || fpSt === "stitching";
        flipAutoBtn.disabled = flipBusy || autoScanRunning || lastAutoScanStatus === "waiting_for_arm";
      }
      syncClearAllFrames();
      renderCleanupScanControls(currentSession, effRig, effScan);

      const titleEl = document.getElementById("autoScanTitle");
      const msgEl = document.getElementById("autoScanMsg");
      const barEl = document.getElementById("autoScanBar");
      const s1ProgWrap = document.getElementById("s1AutoScanProgressWrap");
      const s1ProgBar = document.getElementById("s1AutoScanBar");
      const s1ProgMsg = document.getElementById("s1AutoScanMsg");
      const recBtn = document.getElementById("btnAutoScanRecord");
      const sidePaused = document.getElementById("manualArmSidePanel");
      const heroBtn = document.getElementById("btnHeroMotorizedScan");
      const heroCluster = document.getElementById("heroManualArmCluster");
      const heroTestBtn = document.getElementById("btnTestRigButtonHero");
      const showRigHero = Boolean(effRig?.connected || isRunning || isWaiting);

      const sweepChk = document.getElementById("chkContinuousSweep");
      const sweepHint = document.getElementById("continuousSweepHint");
      if (sweepChk) {
        const sweepSupported = Boolean(effRig?.connected && effRig?.sweep_supported === true);
        const allowSweep = sweepSupported && !manualMode && !isRunning && !isWaiting;
        sweepChk.disabled = !allowSweep;
        if (!sweepSupported || manualMode) sweepChk.checked = false;
        if (sweepHint) {
          if (manualMode) {
            sweepHint.textContent = "Available in Full Auto (2-Axis) mode.";
          } else if (sweepSupported) {
            sweepHint.textContent = "Spins smoothly with 100 Hz angle sync (auto-falls back to stop-and-go if iPhone doesn't support burst sweep).";
          } else {
            sweepHint.textContent = "Requires rig firmware with sweep support (uses stop-and-go otherwise).";
          }
        }
      }
      syncCaptureProfileAndSurfaceUi();
      const activeLedMask = effScan?.led_mask != null ? Number(effScan.led_mask) : Number(effRig?.led_mask || 0);
      const isPsActive = Boolean(
        effScan?.capture_profile === "photometric_4led"
        || activeCaptureProfile === "photometric_4led"
      );
      if (isRunning && (isPsActive || activeLedMask > 0)) {
        updateViewerLivePill({
          stage: "frustums",
          led_mask: activeLedMask,
          photometric_active: isPsActive,
        });
      } else {
        renderViewerLiveLedQuad(activeLedMask, isPsActive && isRunning);
      }

      if (autoScan) {
        if (autoScan.stop_failed || autoScan.status === "stop_failed") {
          showRigStopFailedAlert(autoScan.stop_error || autoScan.error || "Rig did not confirm emergency halt.");
        } else if (autoScan.status === "stopped" || autoScan.status === "completed") {
          hideRigStopFailedAlert();
          if ((prevStatus === "running" || prevStatus === "waiting_for_arm") && autoScan.status === "completed") {
            showToast("Auto-Scan Complete ✓", autoScan.message || "360° scan finished.", "ok", 6000);
          }
        } else if (prevStatus === "running" && autoScan.status === "failed") {
          showToast("Auto-Scan Failed", autoScan.error || autoScan.message || "Auto-Scan did not complete.", "error", 8000);
        }
      }
      syncStudioShellState();

      if (isWaiting) {
        const ringIdx = Number(st.ring_index) || 1;
        const photos = Number(st.captured_photos) || 0;
        const ringWord = ringIdx === 1 ? "ring" : "rings";
        const headerTxt = `Ring ${ringIdx} Complete — Move Arm`;
        const summaryTxt = `${ringIdx} ${ringWord} done · ${photos} photos saved`;
        const guidanceTxt = manualArmGuidanceText(ringIdx, st.next_suggested_deg);
        const btnReady = Boolean(effRig?.connected && effRig.button_ready !== false);
        const autoReconOn = Boolean(document.getElementById("chkAutoRecon")?.checked);
        const canBuild = photos >= 6 || Boolean(st.dry_run);
        const needMoreForBuild = autoReconOn && !canBuild;

        if (barEl) barEl.style.width = "100%";
        if (titleEl) {
          titleEl.style.display = "block";
          titleEl.style.color = "#fcd34d";
          titleEl.textContent = headerTxt;
        }
        if (msgEl) {
          msgEl.textContent = summaryTxt;
          msgEl.style.color = "";
        }
        if (recBtn) recBtn.style.display = "none";
        if (sidePaused) sidePaused.classList.add("show");
        const sideTitle = document.getElementById("manualArmSideTitle");
        const sideSummary = document.getElementById("manualArmSideSummary");
        const sideGuidance = document.getElementById("manualArmSideGuidance");
        const sideTip = document.getElementById("manualArmSideTip");
        const sideNextBtn = document.getElementById("btnManualNextRingSide");
        const sideFinishBtn = document.getElementById("btnManualFinishSide");
        const sideMinRow = document.getElementById("manualArmSideMinRow");
        const sideNoBuildBtn = document.getElementById("btnManualFinishNoBuildSide");
        if (sideTitle) sideTitle.textContent = headerTxt;
        if (sideSummary) sideSummary.textContent = summaryTxt;
        if (sideGuidance) sideGuidance.textContent = guidanceTxt;
        if (sideTip) {
          sideTip.style.display = btnReady ? "block" : "none";
          sideTip.textContent = `Tip: Short-press the rig button to start Ring ${ringIdx + 1} · Hold 1.5 s to stop.`;
        }
        if (sideNextBtn) sideNextBtn.textContent = `▶ Start Ring ${ringIdx + 1}`;
        if (sideFinishBtn) {
          sideFinishBtn.textContent = autoReconOn ? `✓ Finish & Build (${photos})` : `✓ Finish Scan (${photos})`;
          sideFinishBtn.disabled = needMoreForBuild;
        }
        if (sideMinRow) sideMinRow.style.display = needMoreForBuild ? "flex" : "none";
        if (sideNoBuildBtn) sideNoBuildBtn.textContent = `Finish Scan (${photos})`;

        if (heroBtn) heroBtn.style.display = "none";
        if (heroCluster) {
          heroCluster.classList.toggle("show", showRigHero);
          const heroStatus = document.getElementById("heroManualArmStatus");
          const heroGuidance = document.getElementById("heroManualArmGuidance");
          const heroTip = document.getElementById("heroManualArmTip");
          const heroNext = document.getElementById("btnHeroManualNextRing");
          const heroFin = document.getElementById("btnHeroManualFinish");
          const heroNoBuild = document.getElementById("btnHeroManualFinishNoBuild");
          const heroMinNote = document.getElementById("heroManualMinNote");
          if (heroStatus) heroStatus.textContent = `${headerTxt} · ${summaryTxt}`;
          if (heroGuidance) heroGuidance.textContent = guidanceTxt;
          if (heroTip) {
            heroTip.style.display = btnReady ? "inline" : "none";
            heroTip.textContent = `Tip: Short-press the rig button to start Ring ${ringIdx + 1} · Hold 1.5 s to stop.`;
          }
          if (heroNext) heroNext.textContent = `▶ Start Ring ${ringIdx + 1} (360°) [R]`;
          if (heroFin) {
            heroFin.textContent = autoReconOn ? `✓ Finish & Build (${photos})` : `✓ Finish Scan (${photos})`;
            heroFin.disabled = needMoreForBuild;
          }
          if (heroNoBuild) {
            heroNoBuild.style.display = needMoreForBuild ? "inline-flex" : "none";
            heroNoBuild.textContent = `Finish Scan (${photos})`;
          }
          if (heroMinNote) heroMinNote.style.display = needMoreForBuild ? "inline" : "none";
        }
        if (s1ProgWrap) s1ProgWrap.hidden = false;
        if (s1ProgBar) s1ProgBar.style.width = "100%";
        if (s1ProgMsg) s1ProgMsg.textContent = `${headerTxt} · ${summaryTxt} — ${guidanceTxt}`;
        if (heroTestBtn) heroTestBtn.style.display = showRigHero ? "inline-flex" : "none";
        return;
      }

      if (sidePaused) sidePaused.classList.remove("show");
      if (heroCluster) heroCluster.classList.remove("show");
      if (recBtn) recBtn.style.display = "";

      if (isRunning) {
        const ringIdx = Number(st.ring_index) || 1;
        const shotsPerRing = Number(st.shots_per_ring) || 18;
        const ringDone = Number(st.ring_completed_shots ?? 0);
        if (isManualScan) {
          const pct = shotsPerRing ? Math.min(100, Math.round((ringDone / shotsPerRing) * 100)) : 0;
          if (barEl) barEl.style.width = `${pct}%`;
          if (titleEl) {
            titleEl.style.display = "block";
            titleEl.style.color = "var(--cyan)";
            titleEl.textContent = `Ring ${ringIdx} · Spinning 360°`;
          }
          if (msgEl) {
            msgEl.textContent = "Hands off — turntable spinning and capturing photos…";
            msgEl.style.color = "";
          }
          if (s1ProgWrap) s1ProgWrap.hidden = false;
          if (s1ProgBar) s1ProgBar.style.width = `${pct}%`;
          if (s1ProgMsg) s1ProgMsg.textContent = `Ring ${ringIdx} (${ringDone}/${shotsPerRing}) · ${msgEl ? msgEl.textContent : "Capturing photos…"}`;
          if (recBtn) {
            recBtn.textContent = "■ Stop Auto-Scan";
            recBtn.className = "danger";
          }
          if (heroBtn) {
            heroBtn.style.display = showRigHero ? "inline-flex" : "none";
            heroBtn.classList.add("running");
            heroBtn.textContent = `■ Stop Ring ${ringIdx} (${ringDone}/${shotsPerRing})`;
          }
        } else {
          const pct = st.total_shots ? Math.round((st.completed_shots / st.total_shots) * 100) : 0;
          if (barEl) barEl.style.width = `${pct}%`;
          if (titleEl) titleEl.style.display = "none";
          if (msgEl) {
            msgEl.textContent = st.message || "";
            msgEl.style.color = "";
          }
          if (s1ProgWrap) s1ProgWrap.hidden = false;
          if (s1ProgBar) s1ProgBar.style.width = `${pct}%`;
          if (s1ProgMsg) s1ProgMsg.textContent = (msgEl?.textContent || "").trim() || `Scanning (${st.completed_shots || 0}/${st.total_shots || 0})…`;
          if (recBtn) {
            recBtn.textContent = `■ Stop Auto-Scan (${st.completed_shots}/${st.total_shots})`;
            recBtn.className = "danger";
          }
          if (heroBtn) {
            heroBtn.style.display = showRigHero ? "inline-flex" : "none";
            heroBtn.classList.add("running");
            heroBtn.textContent = `■ Stop 360° Scan (${st.completed_shots}/${st.total_shots})`;
          }
        }
        if (heroTestBtn) heroTestBtn.style.display = showRigHero ? "inline-flex" : "none";
        return;
      }

      // Idle / completed / stopped / failed
      if (s1ProgWrap) s1ProgWrap.hidden = true;
      if (s1ProgBar) s1ProgBar.style.width = "0%";
      if (s1ProgMsg) s1ProgMsg.textContent = "";
      if (titleEl) titleEl.style.display = "none";
      if (barEl && st) {
        const pct = st.status === "completed"
          ? 100
          : (st.total_shots ? Math.round((st.completed_shots / st.total_shots) * 100) : 0);
        barEl.style.width = `${pct}%`;
      }
      if (msgEl) {
        const isErr = Boolean(st && (st.stop_failed || st.status === "stop_failed" || st.status === "failed"));
        if (st && st.message) {
          msgEl.textContent = st.message;
        } else {
          msgEl.textContent = manualMode
            ? "Set arm to your first angle (e.g. Low ~20°), then start Ring 1 or press the rig button."
            : "Tape part to mat, then hit Record or press the physical Start button.";
        }
        msgEl.style.color = isErr ? "#fca5a5" : "";
      }
      if (recBtn) {
        recBtn.textContent = manualMode ? "● Start Ring 1 (360°)" : "● Record Full 360° Auto-Scan";
        recBtn.className = "emerald";
      }
      if (heroBtn) {
        heroBtn.style.display = showRigHero ? "inline-flex" : "none";
        heroBtn.classList.remove("running");
        heroBtn.textContent = manualMode ? "● Start Ring 1 (360°) [R]" : "● Start Motorized 360° Scan [R]";
      }
      if (heroTestBtn) heroTestBtn.style.display = showRigHero ? "inline-flex" : "none";
    }

    async function fetchProjectChatEvents(sid, { afterSeq = 0, limit = 300 } = {}) {
      if (!sid) return null;
      try {
        const qs = new URLSearchParams({
          after_seq: String(Math.max(0, Number(afterSeq) || 0)),
          limit: String(Math.max(1, Number(limit) || 300)),
        });
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(sid)}/chat-events?${qs.toString()}`);
        if (res.status === 404 || !res.ok) return null;
        const data = await res.json().catch(() => null);
        if (!data || currentSession?.id !== sid) return null;
        if (Number.isFinite(Number(data.latest_seq))) {
          lastProjectChatSeq = Math.max(lastProjectChatSeq, Number(data.latest_seq));
        }
        if (Array.isArray(data.events)) {
          for (const ev of data.events) {
            const seq = Number(ev?.seq || 0);
            if (Number.isFinite(seq) && seq > lastProjectChatSeq) {
              lastProjectChatSeq = seq;
            }
          }
        }
        const normalizedLease = data.hardware_lease && typeof data.hardware_lease === "object" && !data.hardware_lease.preempted
          ? data.hardware_lease
          : null;
        if (data.hardware_lease !== undefined) {
          activeHardwareLease = normalizedLease;
          syncStudioShellState();
        }
        agentChatRef?.syncFromProjectChat?.({
          events: Array.isArray(data.events) ? data.events : [],
          latest_seq: Number(data.latest_seq ?? lastProjectChatSeq) || 0,
          pending_gates: Array.isArray(data.pending_gates) ? data.pending_gates : [],
          active_targets: Array.isArray(data.active_targets) ? data.active_targets : [],
          active_busy_sources: Array.isArray(data.active_busy_sources) ? data.active_busy_sources : [],
          hardware_lease: normalizedLease,
        });
        return data;
      } catch (_) {
        return null;
      }
    }

    function extractMeshEditPending(edit) {
      if (!edit || typeof edit !== "object") return null;
      if (edit.pending && typeof edit.pending === "object") return edit.pending;
      if (edit.preview_url || edit.status) return edit;
      return null;
    }

    function hideMeshEditPreviewNotice() {
      const el = document.getElementById("meshEditPreviewNotice");
      if (el) el.hidden = true;
    }

    function renderMeshEditPreviewNotice(edit) {
      const slot = document.getElementById("studioStageViewportSlot");
      const pending = extractMeshEditPending(edit);
      if (!slot || !pending?.preview_url) {
        hideMeshEditPreviewNotice();
        return;
      }
      let notice = document.getElementById("meshEditPreviewNotice");
      if (!notice) {
        notice = document.createElement("div");
        notice.id = "meshEditPreviewNotice";
        notice.className = "mesh-edit-preview-notice";
        notice.setAttribute("data-testid", "mesh-edit-preview-notice");
        notice.setAttribute("role", "status");
        notice.setAttribute("aria-live", "polite");
        slot.appendChild(notice);
      }
      const label = document.createElement("span");
      label.textContent = meshEditShowingPreview
        ? "✂️ Previewing AI Mesh Edit (After)"
        : "✂️ Viewing Original Scan (Before)";
      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "sm ghost";
      toggleBtn.setAttribute("data-testid", "mesh-edit-toggle-preview-btn");
      toggleBtn.textContent = meshEditShowingPreview ? "Show Before (Original)" : "Show After (Preview)";
      toggleBtn.addEventListener("click", () => {
        const curPending = extractMeshEditPending(meshEditState);
        if (!curPending?.preview_url) return;
        meshEditShowingPreview = !meshEditShowingPreview;
        studioShellRef?.setStageLayer?.("raw");
        if (meshEditShowingPreview) {
          scanViewport.load(curPending.preview_url, { force: true, keepView: true });
        } else {
          const orig = scanModel(currentSession);
          if (orig) showScanModel(orig, { force: true, keepView: true });
        }
        renderMeshEditPreviewNotice(meshEditState);
      });
      const dismissBtn = document.createElement("button");
      dismissBtn.type = "button";
      dismissBtn.className = "studio-icon-x";
      dismissBtn.setAttribute("aria-label", "Hide preview notice");
      dismissBtn.textContent = "×";
      dismissBtn.addEventListener("click", () => hideMeshEditPreviewNotice());
      notice.replaceChildren(label, toggleBtn, dismissBtn);
      notice.hidden = false;
    }

    async function handleMeshEditUpdated(edit) {
      const prevHadPreview = Boolean(extractMeshEditPending(meshEditState)?.preview_url || meshEditShowingPreview);
      const prevVersion = Number(meshEditState?.version ?? -1);
      meshEditState = edit && typeof edit === "object" ? edit : null;
      if (currentSession) currentSession.mesh_edit = meshEditState;
      const pending = extractMeshEditPending(meshEditState);
      const status = String(pending?.status || meshEditState?.status || "").toLowerCase();
      const previewUrl = pending?.preview_url || "";
      const terminalStatuses = ["accepted", "applied", "undone", "reverted", "rejected", "cancelled", "discarded"];
      if (previewUrl && !terminalStatuses.includes(status) && status !== "failed") {
        meshEditShowingPreview = true;
        studioShellRef?.setStageLayer?.("raw");
        scanViewport.load(previewUrl, { force: true, keepView: true });
        renderMeshEditPreviewNotice(meshEditState);
        return;
      }
      if (
        terminalStatuses.includes(status)
        || status === "failed"
        || (meshEditState && meshEditState.pending === null && (prevHadPreview || (prevVersion >= 0 && Number(meshEditState.version ?? -1) !== prevVersion)))
      ) {
        meshEditShowingPreview = false;
        hideMeshEditPreviewNotice();
        if (status !== "failed") {
          await refreshProject();
          const scan = scanModel(currentSession);
          if (scan) {
            showScanModel(scan, { force: true, keepView: true });
          } else if (meshEditState?.model_url) {
            scanViewport.load(meshEditState.model_url, { force: true, keepView: true });
          }
        }
      }
    }

    function disconnectStudioWS() {
      if (studioWsReconnectTimer) { clearTimeout(studioWsReconnectTimer); studioWsReconnectTimer = null; }
      studioWsConnected = false;
      if (studioWs) {
        studioWs.onopen = null; studioWs.onmessage = null; studioWs.onerror = null; studioWs.onclose = null;
        try { studioWs.close(); } catch (_) {}
        studioWs = null;
      }
    }

    function connectStudioWS(sid) {
      disconnectStudioWS();
      const wsBadge = document.getElementById("wsStudioBadge");
      const proto = location.protocol === "https:" ? "wss" : "ws";
      const sock = new WebSocket(`${proto}://${location.host}/ws/${encodeURIComponent(sid)}?role=studio&device_name=MacStudio`);
      studioWs = sock;
      sock.binaryType = "blob";

      sock.onopen = () => {
        if (studioWs !== sock) return;
        studioWsAttempt = 0;
        studioWsConnected = true;
        const wasReconnect = studioWsHadConnected;
        studioWsHadConnected = true;
        wsBadge.textContent = "● Live";
        wsBadge.className = "status-line online";
        syncStudioShellState();
        if (wasReconnect) {
          void fetchProjectChatEvents(sid, { afterSeq: lastProjectChatSeq });
          void refreshProject();
          void fetchActiveVisionStatus(sid);
          void fetchRigStatusOnce();
        }
      };

      sock.onclose = () => {
        if (studioWs !== sock) return;
        studioWsConnected = false;
        studioWsAttempt += 1;
        const delay = Math.min(8000, 1200 * Math.pow(1.5, Math.min(studioWsAttempt - 1, 5)));
        wsBadge.textContent = "Reconnecting…";
        wsBadge.className = "status-line";
        syncStudioShellState();
        if (activeCadJobId && lastDisplayedCadJob && !shouldSkipPoll({ wsConnected: false, status: lastDisplayedCadJob.status, nowMs: Date.now(), lastPollMs: 0 })) {
          pollCadAgentJob(activeCadJobId, CAD_DISCONNECTED_FALLBACK_POLL_MS);
        }
        studioWsReconnectTimer = setTimeout(() => {
          if (currentSession?.id === sid) connectStudioWS(sid);
        }, delay);
      };

      sock.onmessage = async (ev) => {
        if (studioWs !== sock) return;
        if (ev.data instanceof Blob) { drawLiveFrame(ev.data, sock); return; }
        let msg;
        try { msg = JSON.parse(ev.data); } catch (_) { return; }
        if (msg.type === "devices_updated") {
          renderDevices(msg.devices || [], { liveView: msg.live_view });
        } else if (msg.type === "rig_updated") {
          renderRigState(msg.rig, null);
        } else if (msg.type === "rig_calibration_update" && msg.calibration_run) {
          rigCalWizardRef?.applyLiveUpdate(msg.calibration_run);
          if (msg.calibration_run.rig_calibration && typeof msg.calibration_run.rig_calibration === "object") {
            lastRigCalibration = msg.calibration_run.rig_calibration;
            updateRigCalibrationPill();
          }
        } else if (msg.type === "rig_vibration_update" && msg.vibration_run) {
          rigVibrationRef?.applyLiveUpdate(msg.vibration_run);
        } else if (msg.type === "rig_stop_failed") {
          showRigStopFailedAlert(msg.error || msg.message || "Rig did not confirm emergency stop.");
        } else if (msg.type === "rig_stop_recovered") {
          hideRigStopFailedAlert();
          showToast("Rig Stop Confirmed ✓", msg.message || "Rig halted safely.", "ok", 4500);
        } else if (msg.type === "pipeline_run_updated" && msg.run) {
          const run = msg.run;
          if (!run.session_id || !currentSession?.id || run.session_id === currentSession.id) {
            const idx = pipelineRunsList.findIndex(r => r.run_id === run.run_id);
            if (idx >= 0) pipelineRunsList[idx] = run;
            else pipelineRunsList.unshift(run);
            renderPipelineRunsDropdown();

            const evKind = String(msg.event || "");
            if (shouldAutoNavigateToPipeline(run, { seenAutoNavIds: autoNavigatedPipelineRunIds, eventKind: evKind })) {
              const navKey = evKind === "waiting_input"
                ? `${run.run_id}:waiting:${run.paused_step_index ?? 0}`
                : run.run_id;
              autoNavigatedPipelineRunIds.add(navKey);
              navigateToPipelineProgress(run, { eventKind: evKind, notify: true });
            } else if (activePipelineRunId === run.run_id || !activePipelineRunId) {
              renderPipelineRun(run);
            }

            if (run.status === "completed" || run.status === "failed") {
              if (activePipelineRunId === run.run_id) stopPipelineRunPoll();
              const termKey = `${run.run_id}:${run.status}`;
              if (!notifiedPipelineStatusKeys.has(termKey)) {
                notifiedPipelineStatusKeys.add(termKey);
                const pName = run.pipeline_name || run.pipeline_id || "Pipeline";
                if (run.status === "completed") {
                  showToast("Pipeline Complete ✓", `${pName} finished (${run.run_id}).`, "ok", 7000);
                } else {
                  showToast("Pipeline Failed", `${pName}: ${run.error || "step failed"}`, "error", 9000);
                }
              }
            }
          }
        } else if (msg.type === "pipelines_triggered" && Array.isArray(msg.runs) && msg.runs.length) {
          const matchRun = msg.runs.find(r => r?.run_id && (!r.session_id || !currentSession?.id || r.session_id === currentSession.id)) || msg.runs[0];
          if (matchRun?.run_id) {
            const idx = pipelineRunsList.findIndex(r => r.run_id === matchRun.run_id);
            if (idx >= 0) pipelineRunsList[idx] = matchRun;
            else pipelineRunsList.unshift(matchRun);
            renderPipelineRunsDropdown();
            if (shouldAutoNavigateToPipeline(matchRun, { seenAutoNavIds: autoNavigatedPipelineRunIds, eventKind: "triggered" })) {
              autoNavigatedPipelineRunIds.add(matchRun.run_id);
              navigateToPipelineProgress(matchRun, { eventKind: "triggered", notify: true });
            }
          }
          fetchPipelines().catch(() => {});
        } else if (msg.type === "rig_button" && msg.event) {
          handleRigButtonEvent(msg.event);
        } else if (msg.type === "paired_at_rig") {
          showToast("Phone paired at the rig", `${msg.device_name} can use your Studio now. You can revoke that in the list of paired devices.`, "info", 8000);
          refreshPairedDevices();
        } else if (msg.type === "autoscan_update") {
          renderRigState(msg.rig, msg.auto_scan);
        } else if (msg.type === "frame_added") {
          if (msg.coverage) {
            if (currentSession) currentSession.coverage = msg.coverage;
            drawRadar(msg.coverage);
            const statRingsEl = document.getElementById("statRings");
            if (statRingsEl) {
              statRingsEl.textContent = formatRadarRingSummary(msg.coverage);
            }
            const pctVal = Math.round(msg.coverage.overall_coverage_pct ?? 0);
            const pctEl = document.getElementById("coveragePct");
            if (pctEl && pctVal > 0) pctEl.textContent = `${pctVal}% 4-Ring`;
          }
          if (msg.frame_count != null) {
            const statShotsEl = document.getElementById("statShots");
            if (statShotsEl) statShotsEl.textContent = String(msg.frame_count);
            const shotPill = document.getElementById("scanShotPill");
            if (shotPill && !acceptedCad(currentSession)) {
              const n = Number(msg.frame_count) || 0;
              shotPill.textContent = `${n} shot${n === 1 ? "" : "s"}`;
            }
          }
          const deltaFrame = msg.frame || msg.delta || null;
          if (deltaFrame && currentSession) {
            if (!Array.isArray(currentSession.frames)) currentSession.frames = [];
            const fid = String(deltaFrame.id || deltaFrame.frame_id || "");
            if (fid && !currentSession.frames.some((f) => String(f.id) === fid)) {
              currentSession.frames.push(deltaFrame.id ? deltaFrame : {
                id: fid,
                thumb_url: deltaFrame.thumb_url || "",
                pair_id: deltaFrame.pair_id || "shot",
                rig_pose: deltaFrame.rig_pose || null,
                analysis: {
                  verdict: deltaFrame.verdict || "pass",
                  quality_score: deltaFrame.quality_score ?? null,
                  pose: { detected_markers: deltaFrame.detected_markers ?? 0 },
                },
              });
              const usable = currentSession.frames.filter((f) => f.analysis?.verdict !== "reject").length;
              const total = currentSession.frames.length;
              const sumEl = document.getElementById("frameSummary");
              if (sumEl) sumEl.textContent = `${usable} / ${total} usable`;
              const emptyEl = filmstrip.querySelector(".filmstrip-empty");
              if (emptyEl) emptyEl.remove();
              if (fid && !filmstrip.querySelector(`.frame-card[data-frame-id="${CSS.escape ? CSS.escape(fid) : fid}"]`)) {
                const verdict = deltaFrame.analysis?.verdict || deltaFrame.verdict || "pass";
                const qScore = deltaFrame.analysis?.quality_score ?? deltaFrame.quality_score;
                const card = document.createElement("div");
                card.className = `frame-card ${verdict}`;
                card.dataset.frameId = fid;
                const delBtn = document.createElement("button");
                delBtn.className = "del-btn";
                delBtn.setAttribute("aria-label", "Delete frame");
                delBtn.title = "Delete frame";
                delBtn.dataset.id = fid;
                delBtn.textContent = "×";
                const img = document.createElement("img");
                img.src = deltaFrame.thumb_url || "";
                img.loading = "lazy";
                img.decoding = "async";
                img.alt = "Frame";
                const meta = document.createElement("div");
                meta.className = "frame-meta";
                const badgeRow = document.createElement("div");
                badgeRow.style.cssText = "display:flex;justify-content:space-between;align-items:center;";
                const b1 = document.createElement("span");
                b1.className = "badge b-a";
                b1.textContent = "48MP";
                const b2 = document.createElement("span");
                b2.className = `badge b-${verdict}`;
                b2.textContent = qScore != null ? `${qScore}/100` : String(verdict).toUpperCase();
                badgeRow.append(b1, b2);
                meta.append(badgeRow);
                card.append(delBtn, img, meta);
                filmstrip.prepend(card);
              }
              syncClearAllFrames();
            }
            const rigPose = deltaFrame.rig_pose || null;
            const solvedPose = deltaFrame.analysis?.pose || null;
            const radiusMm = resolveRigVisualDimensions(currentSession?.mat_preset, lastRigSnapshot?.rig_profile).armRadiusMm;
            if (rigPose && (rigPose.turntable_deg != null || rigPose.arm_deg != null)) {
              const tt = Number(rigPose.turntable_deg) || 0;
              const arm = Number(rigPose.arm_deg ?? 25);
              scanViewport.addCameraFrustum({ turntable_deg: tt, arm_deg: arm, radius_mm: radiusMm });
              const overlayOverride = resolveRigOverlayPoseOverride(lastRigSnapshot, { turntable_deg: tt, arm_deg: arm });
              if (overlayOverride !== null) {
                syncScanViewportRigOverlay(lastRigSnapshot, lastAutoScanState, overlayOverride);
              }
            } else if (solvedPose?.pose_valid && solvedPose.azimuth_deg != null && solvedPose.elevation_deg != null) {
              const tt = Number(solvedPose.azimuth_deg) || 0;
              const arm = Number(solvedPose.elevation_deg ?? 25);
              scanViewport.addCameraFrustum({ turntable_deg: tt, arm_deg: arm, radius_mm: radiusMm });
              const overlayOverride = resolveRigOverlayPoseOverride(lastRigSnapshot, { turntable_deg: tt, arm_deg: arm });
              if (overlayOverride !== null) {
                syncScanViewportRigOverlay(lastRigSnapshot, lastAutoScanState, overlayOverride);
              }
            }
          }
          syncCaptureProfileAndSurfaceUi();
          updateViewerLivePill({
            stage: "frustums",
            coverage_pct: msg.coverage?.overall_coverage_pct ?? null,
            frames_integrated: msg.frame_count ?? currentSession?.frames?.length ?? null,
            led_mask: deltaFrame?.led_mask ?? msg.delta?.led_mask ?? lastRigSnapshot?.led_mask ?? 0,
            photometric_active: Boolean(
              deltaFrame?.ps_group_id
              || msg.delta?.ps_group_id
              || activeCaptureProfile === "photometric_4led"
            ),
          });
        } else if (msg.type === "live_mesh_updated") {
          const targetSid = msg.session_id || sid;
          const seq = Number(msg.seq) || 0;
          if (currentSession?.id === targetSid && seq > lastLiveMeshSeq) {
            const opened = projectOpenCount;
            const genAt = liveMeshGeneration;
            lastLiveMeshSeq = seq;
            updateViewerLivePill({
              stage: msg.stage || "hull",
              elapsed_s: msg.elapsed_s ?? null,
              eta_s: msg.eta_s ?? null,
              coverage_pct: msg.coverage_pct ?? null,
              frames_integrated: msg.frames_integrated ?? null,
            });
            projectFetch(`/api/sessions/${encodeURIComponent(targetSid)}/live-mesh?seq=${encodeURIComponent(seq)}`)
              .then(async (res) => {
                if (!res.ok || seq !== lastLiveMeshSeq || genAt !== liveMeshGeneration) return;
                const buf = await res.arrayBuffer();
                if (seq !== lastLiveMeshSeq || genAt !== liveMeshGeneration || opened !== projectOpenCount) return; // another project is open now or scan was discarded
                scanViewport.updateLiveMesh(buf, { stage: msg.stage || "hull" });
              })
              .catch(() => {});
          }
        } else if (msg.type === "printer_dispatch_updated") {
          printerConnectRef?.handleDispatchEvent?.(msg.dispatch);
        } else if (msg.type === "session_updated") {
          await refreshProject();
          void printerConnectRef?.refreshDispatchStatus?.();
        } else if (msg.type === "project_opened") {
          // Opened on the phone or in another Studio window: every screen shows the same project
          if (openingHere) return;
          if (msg.session_id === currentSession?.id) await refreshProject();
          else if (await showProject(msg.session_id)) showToast("Project opened", msg.session_name, "info");
        } else if (msg.type === "reconstruction_update") {
          renderJob(msg.job);
          if (msg.job && String(msg.job.status || "").toLowerCase() === "running") {
            const jStage = String(msg.job.live_stage || msg.job.stage || "").toLowerCase();
            const mappedStage = jStage === "frustums" || jStage === "hull" || jStage === "preview" || jStage === "final" || jStage === "ready"
              ? jStage
              : (jStage === "staging" ? "hull" : jStage === "metrology" ? "final" : "preview");
            updateViewerLivePill({
              stage: mappedStage,
              elapsed_s: msg.job.elapsed_s ?? msg.job.elapsed_seconds ?? null,
              eta_s: msg.job.eta_seconds ?? msg.job.eta_s ?? null,
              coverage_pct: currentSession?.coverage?.overall_coverage_pct ?? null,
              frames_integrated: currentSession?.frames?.length ?? null,
            });
          } else if (msg.job && ["failed", "cancelled"].includes(String(msg.job.status || "").toLowerCase())) {
            hideViewerLivePill();
            if (Number(msg.job.scan_pass) === 2 && currentSession?.id === sid) {
              await refreshProject();
            }
          }
        } else if (msg.type === "reconstruction_complete") {
          renderJob(msg.job);
          scanViewport.clearCameraFrustums();
          syncScanViewportRigOverlay(lastRigSnapshot, lastAutoScanState, { scan_complete: true });
          updateViewerLivePill({
            stage: "ready",
            elapsed_s: msg.job?.elapsed_s ?? msg.job?.elapsed_seconds ?? null,
            eta_s: null,
            coverage_pct: currentSession?.coverage?.overall_coverage_pct ?? 100,
            frames_integrated: currentSession?.frames?.length ?? null,
            metrology: msg.metrology || currentSession?.metrology || null,
          });
          if (msg.metrology && currentSession?.id === sid && !msg.dual_pass_stitch?.same_project) {
            showNewMetrology(msg.metrology, { crossFadeMs: 220, keepView: true });
          }
          if (msg.dual_pass_stitch?.same_project && currentSession?.id === sid) {
            const rmsTxt = msg.dual_pass_stitch.icp_rms_mm != null ? ` (±${msg.dual_pass_stitch.icp_rms_mm} mm RMS)` : "";
            showToast("360° Flip Stitch Complete!", `Side 1 + Side 2 merged${rmsTxt}.`, "ok");
            await refreshProject();
            const stUrl = msg.dual_pass_stitch.download_url || `/api/sessions/${encodeURIComponent(sid)}/artifacts/stitched_full_360_mm.stl`;
            loadSTLIntoViewer(stUrl);
          } else {
            if (Number(msg.job?.scan_pass) === 2 && currentSession?.id === sid) {
              await refreshProject();
            }
            notifyReconOutcome("complete", msg.job, msg.metrology, sid);
          }
        } else if (msg.type === "autopilot_update" && msg.autopilot_state) {
          if (currentSession?.id === sid) {
            currentSession.autopilot_state = msg.autopilot_state;
            renderAutopilotUI(currentSession);
            renderWorkflowCheckpointsUI(currentSession);
            if (msg.autopilot_state.stage === "cad_running") {
              if (typeof announceRunBrief === "function") announceRunBrief("Autopilot CAD", { notes: currentSession.auto_pipeline?.notes || "", runKey: msg.autopilot_state.cad_job_id || "" });
            }
          }
        } else if (msg.type === "checkpoint_updated") {
          if (currentSession?.id === (msg.session_id || sid)) {
            if (msg.workflow_checkpoints) currentSession.workflow_checkpoints = msg.workflow_checkpoints;
            if (msg.checkpoint_summary) currentSession.checkpoint_summary = msg.checkpoint_summary;
            if (msg.autopilot_state) currentSession.autopilot_state = msg.autopilot_state;
            renderWorkflowCheckpointsUI(currentSession);
            renderAutopilotUI(currentSession);
            studioShellRef?.syncStage1Panel?.();
            const sum = resolveCheckpointSummary(currentSession);
            if (msg.checkpoint && sum[msg.checkpoint]?.status === "waiting_approval") {
              showToast(
                "Approval needed",
                sum[msg.checkpoint].reason || `Approve '${sum[msg.checkpoint].short_label}' to continue.`,
                "warn",
                9000
              );
            }
          }
        } else if (msg.type === "autopilot_dispatched") {
          if (currentSession?.id === sid) {
            if (msg.result) currentSession.autopilot_result = msg.result;
            if (msg.autopilot_state) currentSession.autopilot_state = msg.autopilot_state;
            renderAutopilotUI(currentSession);
            renderWorkflowCheckpointsUI(currentSession);
          }
        } else if (msg.type === "active_vision_update" && msg.activity) {
          const act = msg.activity;
          if (activeVisionStatus && currentSession?.id === (act.session_id || msg.session_id || sid)) {
            if (Number.isFinite(Number(act.shots_used))) activeVisionStatus.shots_used = Number(act.shots_used);
            if (Number.isFinite(Number(act.shot_limit)) && Number(act.shot_limit) > 0) {
              activeVisionStatus.max_shots = Number(act.shot_limit);
            }
          }
          applyActiveVisionActivity(act);
        } else if (msg.type === "active_vision_status_changed") {
          const avSid = msg.session_id || sid;
          if (currentSession?.id === avSid) {
            fetchActiveVisionStatus(avSid);
            renderAutopilotUI(currentSession);
          }
        } else if (msg.type === "camera_optics_updated") {
          const optSid = msg.session_id || sid;
          if (currentSession?.id === optSid) {
            if (Number.isFinite(Number(msg.zoom_factor)) && Number(msg.zoom_factor) > 0) {
              const zVal = Number(msg.zoom_factor);
              remoteZoomFactor = zVal;
              if (Array.isArray(currentSession.connected_devices)) {
                currentSession.connected_devices = currentSession.connected_devices.map((d) => (
                  d && d.role !== "studio" ? { ...d, zoom_factor: zVal } : d
                ));
              }
            }
            const src = String(msg.source || "ai_prescan");
            remoteZoomSource = (src === "ai_prescan_reset" || src === "auto_scan_reset") ? "manual" : src;
            if (typeof msg.torch_enabled === "boolean") {
              remoteTorchOn = msg.torch_enabled;
            }
            if (msg.focus_position === "auto" || msg.focus_mode === "auto") {
              remoteFocusLocked = false;
              remoteFocusPosition = null;
              remoteFocusSource = "auto";
            } else if (Number.isFinite(Number(msg.focus_position))) {
              remoteFocusLocked = true;
              remoteFocusPosition = Number(msg.focus_position);
              remoteFocusSource = "manual";
            }
            renderRemoteCamera();
            syncStudioShellState();
          }
        } else if (msg.type === "prescan_setup_updated" && msg.prescan_setup) {
          const psSid = msg.session_id || sid;
          if (currentSession?.id === psSid) {
            currentSession.prescan_setup = msg.prescan_setup;
            if (msg.prescan_setup.applied_plan && currentSession.auto_pipeline) {
              currentSession.auto_pipeline.prescan_optics_plan = msg.prescan_setup.applied_plan;
            }
            renderPrescanSetupUI(currentSession);
            if (msg.prescan_setup.status === "awaiting_part_removal") {
              showToast(
                "Scale calibration needed",
                String(msg.prescan_setup.calibration_request?.reason || "Remove the part briefly or click Override to continue."),
                "warn",
                9000
              );
            } else if (msg.prescan_setup.status === "awaiting_part_replace") {
              showToast(
                "Scale calibrated ✓",
                "Place the part back on the platter and click Start Scan.",
                "ok",
                7000
              );
            }
          }
        } else if (msg.type === "part_flip_requested" && msg.flip_request) {
          const flipSid = msg.session_id || sid;
          if (currentSession?.id === flipSid) {
            currentSession.part_flip_request = msg.flip_request;
            renderAiFlipRequestBanner(msg.flip_request);
          }
          showToast(
            "Agent requested part flip",
            String(msg.flip_request.reason || "Please flip the part over on the platter."),
            "warn",
            10000
          );
        } else if (msg.type === "part_flip_updated" && msg.flip_request) {
          const flipSid = msg.session_id || sid;
          if (currentSession?.id === flipSid) {
            currentSession.part_flip_request = msg.flip_request;
            renderAiFlipRequestBanner(msg.flip_request);
          }
        } else if (msg.type === "project_chat_event" && msg.event) {
          const evSid = msg.session_id || sid;
          if (currentSession?.id === evSid) {
            const evSeq = Number(msg.event?.seq || msg.latest_seq || 0);
            if (Number.isFinite(evSeq) && evSeq > lastProjectChatSeq) {
              lastProjectChatSeq = evSeq;
            }
            agentChatRef?.upsertProjectEvent?.(msg.event);
          }
        } else if (msg.type === "project_activity_state") {
          const actSid = msg.session_id || sid;
          if (currentSession?.id === actSid) {
            const nextLease = msg.hardware_lease !== undefined
              ? (msg.hardware_lease && typeof msg.hardware_lease === "object" && !msg.hardware_lease.preempted ? msg.hardware_lease : null)
              : activeHardwareLease;
            if (msg.hardware_lease !== undefined) {
              activeHardwareLease = nextLease;
              syncStudioShellState();
            }
            agentChatRef?.setActivityState?.({
              active_targets: Array.isArray(msg.active_targets) ? msg.active_targets : [],
              active_busy_sources: Array.isArray(msg.active_busy_sources) ? msg.active_busy_sources : [],
              pending_gates: Array.isArray(msg.pending_gates) ? msg.pending_gates : [],
              hardware_lease: nextLease,
            });
          }
        } else if (msg.type === "hardware_lease_updated") {
          const leaseSid = msg.session_id || sid;
          if (currentSession?.id === leaseSid) {
            activeHardwareLease = msg.lease && typeof msg.lease === "object" && !msg.lease.preempted
              ? msg.lease
              : null;
            agentChatRef?.setActivityState?.({ hardware_lease: activeHardwareLease });
            syncStudioShellState();
          }
        } else if (msg.type === "mesh_edit_updated" && msg.mesh_edit) {
          const editSid = msg.session_id || sid;
          if (currentSession?.id === editSid) {
            await handleMeshEditUpdated(msg.mesh_edit);
          }
        } else if (msg.type === "cad_job_updated") {
          handleCadJobUpdatedEvent(msg, {
            currentSessionId: currentSession?.id || sid,
            activeCadJobId,
            dirtyFlags: {
              cadContextDirty,
              cadConnectorFormDirty,
              resumeUserEdited: Boolean(usageLimitResumeSwitcher?.state?.userEdited),
              failedResumeUserEdited: false,
            },
            onTelemetryPatch: (patch) => {
              if (lastDisplayedCadJob && lastDisplayedCadJob.id === patch.id) {
                if (patch.status) lastDisplayedCadJob.status = patch.status;
                if (patch.stage) lastDisplayedCadJob.stage = patch.stage;
                if (typeof patch.process_alive === "boolean") lastDisplayedCadJob.process_alive = patch.process_alive;
                if (patch.elapsed_seconds !== undefined) lastDisplayedCadJob.elapsed_seconds = patch.elapsed_seconds;
                if (patch.last_activity_age_seconds !== undefined) lastDisplayedCadJob.last_activity_age_seconds = patch.last_activity_age_seconds;
                if (patch.queue_position !== null) lastDisplayedCadJob.queue_position = patch.queue_position;
                renderCadLiveBanner(lastDisplayedCadJob);
              }
            },
            onRefreshJob: (jobId) => {
              selectCadAgentJob(jobId);
            },
          });
          const cj = msg.job || msg;
          const cStatus = String(cj?.status || "").toLowerCase();
          const cScanId = String(cj?.scan_id || sid || "");
          if (cj?.id && currentSession?.id === cScanId && ["completed", "failed", "handoff_ready"].includes(cStatus)) {
            const nKey = `${cj.id}:${cStatus}`;
            if (lastAutopilotCadNotifyKey !== nKey) {
              lastAutopilotCadNotifyKey = nKey;
              if (cStatus === "completed") {
                playReconCompleteChime();
                showToast("CAD Ready for Inspection!", `Job ${cj.id} finished — open CAD workspace to inspect.`, "ok", 8000);
              } else if (cStatus === "failed") {
                playReconFailedChime();
                showToast("CAD Rebuild Needs Attention", `Job ${cj.id} failed QA or hit an error.`, "error", 8000);
              } else if (cStatus === "handoff_ready") {
                showToast("CAD Job Waiting for Input", `Job ${cj.id} needs attention in CAD workspace.`, "warn", 8000);
              }
              if (currentSession.auto_pipeline?.auto_cad) {
                refreshProject();
              }
            }
          }
        }
      };
    }

    // -----------------------------------------------------------------------
    // PROJECTS: one scan = one project. Exactly one is open, and every screen shows only that one.
    // -----------------------------------------------------------------------

    /** Forget everything on screen that belonged to the project being left. */
    function clearProjectScreen(opts) {
      const preserveCadContext = Boolean(opts && opts.preserveCadContext);
      projectOpenCount += 1;
      stopAutoBurst();
      stopPipelineRunPoll();
      closeLightbox();
      closeFilePreviewModal();
      closeCadAnnotateModal();
      document.getElementById("toastStack").innerHTML = "";

      // Scan
      lastAutoScanStatus = null;
      lastAutoScanState = null;
      autoScanRunning = false;
      clearFramesAsking = false;
      lastLiveMeshSeq = 0;
      lastProjectChatSeq = 0;
      loadedProjectChatSid = null;
      activeHardwareLease = null;
      meshEditOpen = false;
      meshEditState = null;
      meshEditShowingPreview = false;
      studioWsHadConnected = false;
      hideMeshEditPreviewNotice();
      clearStudioMesh();
      clearCadMesh();
      if (typeof studioShellRef !== "undefined") {
        pinManagerRef?.setSession(null, { force: true });
        agentChatRef?.setSession(null, { force: true });
        studioShellRef?.resetForProject();
      }
      document.getElementById("autoScanBar").style.width = "0%";
      document.getElementById("autoScanMsg").textContent = "";
      const s1ProgWrap = document.getElementById("s1AutoScanProgressWrap");
      const s1ProgBar = document.getElementById("s1AutoScanBar");
      const s1ProgMsg = document.getElementById("s1AutoScanMsg");
      if (s1ProgWrap) s1ProgWrap.hidden = true;
      if (s1ProgBar) s1ProgBar.style.width = "0%";
      if (s1ProgMsg) s1ProgMsg.textContent = "";
      renderRigState(lastRigSnapshot, null);
      document.getElementById("rescaleKnownMm").value = "";
      document.getElementById("proStatusBadge").textContent = proStatusDefault;
      const live = document.getElementById("liveViewCanvas");
      live.getContext("2d").clearRect(0, 0, live.width, live.height);
      lastLiveFrameAtMs = 0;
      chooseFlipProject(null);
      document.getElementById("scanNextStepInfo").textContent = "";
      document.querySelectorAll("#metrologyBox a, #cadCleanLinks a, #stitchLinks a, #orthoDebugLink").forEach(a => a.removeAttribute("href"));

      // Mesh → CAD
      resetCadJobPanel();
      ["cadPartName", "cadNotes", "cadMeasurementMm"].forEach(id => { document.getElementById(id).value = ""; });
      if (typeof setProjectNotes === "function") setProjectNotes("");
      document.getElementById("cadConfirmScale1to1").checked = false;
      renderAiFlipRequestBanner(null);
      lastAutoOpenedPrescanKey = null;
      remoteZoomSource = "manual";
      renderPrescanSetupUI(null);
      if (!preserveCadContext && typeof resetCadContextForm === "function") {
        resetCadContextForm({ includeGoal: true, collapseDrawer: true, markDirty: false });
      }
      if (typeof hydrateStudioDefaultsToForm === "function") {
        hydrateStudioDefaultsToForm({ preserveCadContext });
      }
      if (typeof resetCadContinuationState === "function") {
        resetCadContinuationState();
      }

      // Extensions
      extJobs = [];
      selectedExtJobId = null;
      pipelineRunsList = [];
      activePipelineRunId = null;
      autoNavigatedPipelineRunIds.clear();
      notifiedPipelineStatusKeys.clear();
      document.getElementById("extRunStatusMsg").textContent = "";
      document.getElementById("extJobsCount").textContent = "0 jobs";
      setExtJobDetail("");
      renderExtensionJobs(selectedExtId);
      renderPipelineRunsDropdown();
      document.getElementById("pipeRunCard").style.display = "none";
      const progEl = document.getElementById("pipeRunProgress");
      if (progEl) progEl.replaceChildren();
      document.getElementById("pipeRunMeta").textContent = "";
      document.getElementById("pipeRunStepsList").innerHTML = "";
      document.getElementById("pipeResumePrompt").textContent = "";
      document.getElementById("pipeResumeReplyInput").value = "";
      const ext = extensionsList.find(e => e.id === selectedExtId);
      if (ext?.connected) renderExtensionFields(ext);
    }

    let showingProject = { id: null, done: null };
    let openingHere = 0; // this window asked for the change itself, so it need not react to the announcement

    /** Show a project that Studio already has open. Returns false if another one was opened meanwhile. */
    function showProject(id) {
      if (showingProject.id === id && showingProject.done) return showingProject.done;
      const run = { id, done: null };
      showingProject = run;
      run.done = (async () => {
        try {
          const resp = await fetch(`/api/sessions/${encodeURIComponent(id)}`);
          if (showingProject !== run) return false;
          if (!resp.ok) {
            showToast("Could not open project", `HTTP ${resp.status}`, "error");
            return false;
          }
          const s = await resp.json();
          if (showingProject !== run) return false;
          const preserveCadContext = Boolean(currentSession?.id === s.id && cadContextDirty);
          clearProjectScreen({ preserveCadContext });
          renderSession(s, { switchedSession: true });
          studioShellRef?.showDefaultLayer?.();
          document.getElementById("cadPartName").value = s.name;
          if (typeof hydrateCadContextFromSession === "function") hydrateCadContextFromSession(s);
          renderAutopilotUI(s);
          syncSaveAsDefaultButton();
          renderReferencePhotoStatus(s.reference_photos?.length || 0);
          connectStudioWS(s.id);
          window.scrollTo(0, 0);
          fetchCadAgentStatus();
          fetchActiveVisionStatus(s.id);
          fetchPipelines();
          if (extensionsList.find(e => e.id === selectedExtId)?.connected) fetchExtensionJobs(selectedExtId);
          return true;
        } finally {
          if (showingProject === run) showingProject = { id: null, done: null };
        }
      })();
      return run.done;
    }

    /** Re-read the open project from disk, for example after a new photo or a finished step. */
    async function refreshProject() {
      if (!currentSession) return;
      const resp = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}`);
      if (resp.ok) renderSession(await resp.json());
    }

    async function projectRequest(url, payload) {
      openingHere += 1;
      try {
        const res = await fetch(url, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload || {}),
        });
        const out = await res.json().catch(() => ({}));
        if (res.ok) return out;
        showToast("Could not change project", out.detail || `HTTP ${res.status}`, "warn", 7000);
      } catch (err) {
        showToast("Could not change project", "Studio did not answer. Try again in a moment.", "warn", 7000);
      } finally {
        openingHere -= 1;
      }
      return null;
    }

    /** The one way to switch projects. Studio remembers the choice and moves the phone along. */
    async function openProject(id) {
      const opened = await projectRequest(`/api/projects/${encodeURIComponent(id)}/open`);
      return opened ? showProject(opened.id) : false;
    }

    const UNTITLED_PROJECT_NAME = "Untitled Part";
    let createProjectSeq = 0;

    async function createProject(name, matPreset, extraPayload = {}) {
      const seq = ++createProjectSeq;
      const extra = extraPayload && typeof extraPayload === "object" ? extraPayload : {};
      const resolvedName = String(name || "").trim() || UNTITLED_PROJECT_NAME;
      const resolvedMat = matPreset || studioDefaults?.default_mat_preset || "standard";
      const payload = { name: resolvedName, mat_preset: resolvedMat, ...extra };
      const created = await projectRequest("/api/projects/new", payload);
      if (!created || seq !== createProjectSeq) return false;
      // The old part leaves the screen now, not when the new project has finished loading. Its connection closes
      // too, so a late frame or live mesh of the old project cannot come back.
      const sameProject = created.id === currentSession?.id;
      const nextName = created.name || resolvedName;
      disconnectStudioWS();
      clearProjectScreen({ preserveCadContext: sameProject && cadContextDirty });
      if (!sameProject) {
        currentSession = null;
        const topName = document.getElementById("studioTopProjectName");
        if (topName) topName.textContent = nextName;
        const activeTitle = document.getElementById("activeSessionTitle");
        if (activeTitle) activeTitle.textContent = nextName;
        const navName = document.getElementById("navProjectName");
        if (navName) navName.textContent = nextName;
        studioShellRef?.setPendingProjectName?.(nextName);
      }
      studioShellRef?.setStage?.(1);
      const shown = await showProject(created.id);
      if (seq !== createProjectSeq) return false;
      if (typeof fetchProjects === "function") void fetchProjects();
      if (!shown && !currentSession) await openCurrentOrLatestProject();
      return shown;
    }

    async function fetchProjects() {
      try {
        const res = await fetch("/api/sessions");
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        allProjects = await res.json();
        projectsLoadState = "ready";
      } catch (_) {
        projectsLoadState = "failed"; // the dialog says so, and keeps any list it already has
      }
      syncStudioShellState();
      return allProjects;
    }

    /** At startup, and after the open project was deleted. */
    async function openCurrentOrLatestProject() {
      const current = await (await fetch("/api/projects/current")).json();
      if (current.id) return showProject(current.id);
      const list = await fetchProjects();
      if (projectsLoadState === "failed") { // an unread list is not an empty one, so don't start a new project
        showToast("Could not load your projects", "Reload the page once Studio is running.", "error", 8000);
        return;
      }
      let saved = null;
      try { saved = localStorage.getItem("orbitscan_last_session_id"); } catch (_) {} // written by earlier versions
      const target = list.find(p => p.id === saved) || list[0];
      return target ? openProject(target.id) : createProject();
    }

    function triggerSyncedShot() {
      if (studioWs && studioWs.readyState === WebSocket.OPEN) {
        playStudioBeep(1020);
        studioWs.send(JSON.stringify({ type: "trigger_capture", lead_ms: 90 }));
      } else {
        showToast("Studio WebSocket offline", "Reconnecting before shutter capture…", "warn");
      }
    }

    /** Photos can't be cleared while an Auto-Scan takes more or a 3D build reads them. */
    function frameClearBlocked() {
      const build = reconJobState.sessionId === currentSession?.id ? reconJobState.status : currentSession?.reconstruction?.status;
      return autoScanRunning || build === "running" || build === "queued";
    }

    /** "Clear All" asks once more, with the number of photos, before anything is deleted. */
    function syncClearAllFrames() {
      const count = (currentSession?.frames || []).length;
      if (!count) clearFramesAsking = false;
      const blocked = frameClearBlocked();
      const btn = document.getElementById("btnClearAllFrames");
      btn.hidden = !count || clearFramesAsking;
      btn.disabled = blocked || clearFramesBusy;
      btn.title = blocked ? "Stop the Auto-Scan or 3D build first" : "Delete every captured photo in this project";
      document.getElementById("clearFramesConfirm").hidden = !clearFramesAsking;
      document.getElementById("clearFramesConfirmText").textContent = `Clear all ${count} frame${count === 1 ? "" : "s"}?`;
      document.getElementById("btnClearFramesConfirm").disabled = blocked || clearFramesBusy;
      document.getElementById("btnClearFramesCancel").disabled = clearFramesBusy;
    }

    function askClearFrames(asking) {
      clearFramesAsking = asking;
      syncClearAllFrames();
      // Cancel gets the focus, so Enter or a second tap can't delete by accident
      document.getElementById(asking ? "btnClearFramesCancel" : "btnClearAllFrames").focus({ preventScroll: true });
    }
    document.getElementById("btnClearAllFrames").addEventListener("click", () => askClearFrames(true));
    document.getElementById("btnClearFramesCancel").addEventListener("click", () => askClearFrames(false));
    document.getElementById("clearFramesConfirm").addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !clearFramesBusy) { e.stopPropagation(); askClearFrames(false); }
    });
    document.getElementById("btnClearFramesConfirm").addEventListener("click", async () => {
      const sid = currentSession?.id;
      if (!sid || clearFramesBusy || frameClearBlocked()) return;
      clearFramesBusy = true;
      syncClearAllFrames();
      try {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(sid)}/frames`, { method: "DELETE" });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          const why = typeof data.detail === "string" ? data.detail : `HTTP ${res.status}`;
          showToast(res.status === 409 ? "Can't clear the frames yet" : "Couldn't clear the frames", why, res.status === 409 ? "warn" : "error");
          return;
        }
        const n = Number(data.deleted) || 0;
        clearFramesAsking = false;
        showToast(`Cleared ${n} frame${n === 1 ? "" : "s"}`, "Capture or import new photos to start over.", "ok");
        await refreshProject();
      } catch (err) {
        if (err instanceof ProjectChanged) return;
        showToast("Couldn't clear the frames", String(err?.message || err), "error");
      } finally {
        clearFramesBusy = false;
        syncClearAllFrames();
      }
    });

    document.getElementById("btnCleanBlurry").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Cleaning…", async () => {
      if (!currentSession) return;
      const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/frames/clean-blurry`, {
        method: "POST",
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Could not clean blurry frames", err.detail || res.statusText, "error");
        return;
      }
      const out = await res.json();
      const deleted = Number(out.deleted) || 0;
      const tracked = Number(out.tracked_poses) || 0;
      const totalQueued = Array.isArray(out.cleanup_targets) ? out.cleanup_targets.length : tracked;
      if (totalQueued > 0) {
        showToast(
          `Cleaned ${deleted} blurry frame${deleted === 1 ? "" : "s"}`,
          `${tracked} angle${tracked === 1 ? "" : "s"} saved — tap Run Clean-Up Scan to re-shoot those spots.`,
          "ok",
          6000,
        );
      } else {
        showToast("Blurry frames removed", `Deleted ${deleted} rejected frame(s).`, "ok");
      }
      await refreshProject();
    }));

    function formatCleanupTargetsByRing(targets) {
      const counts = new Map();
      for (const t of targets) {
        const arm = Math.round(Number(t.arm_deg));
        if (!Number.isFinite(arm)) continue;
        counts.set(arm, (counts.get(arm) || 0) + 1);
      }
      return [...counts.entries()]
        .sort((a, b) => a[0] - b[0])
        .map(([arm, n]) => `${arm}° ×${n}`)
        .join(" · ");
    }

    function renderCleanupScanControls(session, rig, autoScan) {
      const banner = document.getElementById("cleanupScanBanner");
      const summaryEl = document.getElementById("cleanupScanSummary");
      const hintEl = document.getElementById("cleanupScanHint");
      const runBtn = document.getElementById("btnRunCleanupScan");
      const dismissBtn = document.getElementById("btnDismissCleanup");
      const sideBtn = document.getElementById("btnSideCleanupScan");
      if (!banner || !summaryEl || !hintEl || !runBtn || !dismissBtn || !sideBtn) return;

      const targets = Array.isArray(session?.cleanup_targets) ? session.cleanup_targets : [];
      const isCleanupRunning = Boolean(autoScan && autoScan.is_cleanup && autoScan.status === "running");
      const otherScanActive = Boolean(
        autoScan && !autoScan.is_cleanup && (autoScan.status === "running" || autoScan.status === "waiting_for_arm")
      );
      const rigOnline = Boolean(rig?.connected);

      if (!session || (targets.length === 0 && !isCleanupRunning)) {
        banner.hidden = true;
        sideBtn.style.display = "none";
        return;
      }

      banner.hidden = false;
      sideBtn.style.display = "inline-flex";
      const breakdown = formatCleanupTargetsByRing(targets);

      if (isCleanupRunning) {
        const done = Number(autoScan.completed_shots) || 0;
        const total = Number(autoScan.total_shots) || targets.length;
        summaryEl.textContent = `Clean-Up Scan running (${done}/${total})`;
        hintEl.textContent = autoScan.message || "Settling longer and retrying blurry angles automatically…";
        runBtn.textContent = `■ Stop Clean-Up (${done}/${total})`;
        runBtn.className = "danger sm";
        runBtn.disabled = false;
        dismissBtn.hidden = true;
        sideBtn.textContent = `■ Stop Clean-Up (${done}/${total})`;
        sideBtn.className = "danger sm";
        sideBtn.disabled = false;
        return;
      }

      const n = targets.length;
      summaryEl.textContent = `${n} blurry spot${n === 1 ? "" : "s"} ready to re-shoot${breakdown ? ` (${breakdown})` : ""}`;
      if (!rigOnline) {
        hintEl.textContent = "Connect the ESP32 rig to run a Clean-Up Scan for these saved angles.";
      } else if (otherScanActive) {
        hintEl.textContent = "Stop or finish the active scan before running Clean-Up Scan.";
      } else if (rigArmMode === "manual") {
        hintEl.textContent = "Manual Arm mode: shoots one ring at a time with 500 ms settle + up to 2 sharpness retries.";
      } else {
        hintEl.textContent = "Re-visits only these angles (500 ms settle + up to 2 automatic sharpness retries).";
      }
      runBtn.textContent = `🎯 Run Clean-Up Scan (${n})`;
      runBtn.className = "primary sm";
      runBtn.disabled = !rigOnline || otherScanActive;
      dismissBtn.hidden = false;
      sideBtn.textContent = `🎯 Clean-Up Scan (${n})`;
      sideBtn.className = "primary sm";
      sideBtn.disabled = !rigOnline || otherScanActive;
    }

    async function runCleanupScan() {
      if (!currentSession) return;
      if (lastAutoScanState?.is_cleanup && lastAutoScanState.status === "running") {
        await stopMotorizedAutoScan();
        return;
      }
      rigArmMode = (localStorage.getItem("orbitscan_rig_arm_mode") === "manual") ? "manual" : "auto";
      const manualMode = rigArmMode === "manual";
      const hasPhoneConnected = Boolean(
        lastPhoneConnected || (currentSession.connected_devices && currentSession.connected_devices.length > 0)
      );
      const isSimDryRun = Boolean(lastRigSnapshot?.is_simulated && !hasPhoneConnected);
      const cleanupMaxPolys = getSelectedReconMaxPolys();
      const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/auto-scan/cleanup`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          manual_arm: manualMode,
          settle_ms: isSimDryRun ? 50 : 500,
          max_retries: 2,
          dry_run: isSimDryRun,
          auto_reconstruct: false,
          auto_connect_rig: true,
          detail: document.getElementById("reconDetail").value,
          ...(cleanupMaxPolys > 0 ? { max_polys: cleanupMaxPolys } : {}),
          cpu_mode: document.getElementById("reconCpuMode")?.value || "balanced",
          preset: activeScanPresetId,
        }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Clean-Up Scan could not start", err.detail || res.statusText, "error");
        return;
      }
      renderRigState(null, await res.json());
      showToast(
        "Clean-Up Scan Started",
        isSimDryRun
          ? "Testing motion across saved blurry positions (dry-run)."
          : "Re-visiting blurry spots with calmer settling and automatic sharpness retries.",
        "ok",
      );
    }

    document.getElementById("btnRunCleanupScan")?.addEventListener("click", () => runCleanupScan());
    document.getElementById("btnSideCleanupScan")?.addEventListener("click", () => runCleanupScan());
    document.getElementById("btnDismissCleanup")?.addEventListener("click", async () => {
      if (!currentSession) return;
      const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/cleanup-targets`, {
        method: "DELETE",
      });
      if (!res.ok) {
        showToast("Could not dismiss clean-up targets", `HTTP ${res.status}`, "error");
        return;
      }
      await refreshProject();
    });

    // Drag & Drop 48MP Photos on Filmstrip
    const fpPanel = document.getElementById("filmstripPanel");
    fpPanel.addEventListener("dragover", (e) => { e.preventDefault(); fpPanel.classList.add("drop-active"); });
    fpPanel.addEventListener("dragleave", () => fpPanel.classList.remove("drop-active"));
    fpPanel.addEventListener("drop", (e) => {
      e.preventDefault();
      fpPanel.classList.remove("drop-active");
      const files = e.dataTransfer?.files;
      if (files && files.length) {
        handleImport(files, "single", "iPhone 48MP (Dropped)");
      }
    });

    document.getElementById("btnSyncCapture").addEventListener("click", triggerSyncedShot);
    window.addEventListener("keydown", (e) => {
      if (anyModalOpen()) { handleModalKeydown(e); return; }
      if (e.code === "Escape") { return; }
      if (studioShellRef?.isAnyDrawerOpen?.()) return;
      if (document.activeElement?.closest?.("#agentChatPanel, #studioProjectsDrawer, #studioRigDrawer")) return;
      if (activeTab !== "scan") return;
      const el = document.activeElement;
      const tag = el?.tagName || "";
      if (["INPUT", "TEXTAREA", "SELECT", "BUTTON", "A"].includes(tag) || el?.isContentEditable) return;
      if (e.code === "Space") {
        e.preventDefault();
        triggerSyncedShot();
      } else if (e.code === "KeyR" && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        if (autoScanRunning) stopMotorizedAutoScan();
        else if (lastAutoScanStatus === "waiting_for_arm") startNextManualArmRing();
        else requestStartMotorizedAutoScan();
      }
    });

    function stopAutoBurst() {
      clearInterval(autoTimer); clearInterval(autoCountdownTimer);
      autoTimer = null; autoCountdownTimer = null;
      document.getElementById("btnAutoBurst").textContent = "Auto Turntable: Off";
    }

    document.getElementById("btnAutoBurst").addEventListener("click", (e) => {
      if (autoTimer) {
        stopAutoBurst();
      } else {
        const sec = Number(document.getElementById("intervalSec").value) || 4;
        const fireAndReset = () => { triggerSyncedShot(); nextAutoFireAt = Date.now() + sec * 1000; };
        fireAndReset();
        autoTimer = setInterval(fireAndReset, sec * 1000);
        autoCountdownTimer = setInterval(() => {
          const rem = Math.max(0, (nextAutoFireAt - Date.now()) / 1000);
          e.target.textContent = `Auto: ${rem.toFixed(1)}s (Stop)`;
        }, 150);
      }
    });

    // Projects dialog. With `onPick` it only picks a second scan for a merge and leaves the open project alone.
    const projectsModal = document.getElementById("projectsModal");
    const newProjectForm = document.getElementById("newProjectForm");
    let projectPick = null;

    function closeProjects() {
      closeModal(projectsModal);
      projectPick = null;
    }

    async function openProjects({ onPick = null, focusNew = false } = {}) {
      projectPick = onPick;
      document.getElementById("projectsModalTitle").textContent = onPick ? "Choose the scan of the flipped part" : "Projects";
      newProjectForm.hidden = Boolean(onPick);
      const newMatEl = document.getElementById("newMatPreset");
      if (newMatEl && studioDefaults?.default_mat_preset) {
        newMatEl.value = studioDefaults.default_mat_preset;
      }
      document.getElementById("projectSearch").value = "";
      renderProjectGrid();
      openModal(projectsModal, closeProjects);
      document.getElementById(focusNew ? "newProjectName" : "projectSearch").focus();
      await fetchProjects();
      renderProjectGrid();
    }

    function formatProjectDate(iso) {
      const d = new Date(iso || "");
      return Number.isNaN(d.getTime()) ? "" : d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
    }

    const PROJECT_ACTIVITY = { scanning: "Scanning now", building: "Building 3D model", cad: "AI CAD working" };

    function projectBadges(p) {
      const badges = [];
      const add = (cls, text) => badges.push(`<span class="badge ${cls}">${escHtml(text)}</span>`);
      if (p.activity) add("b-a", `● ${PROJECT_ACTIVITY[p.activity]}`);
      if (p.has_cad_rebuild) {
        const cls = p.cad_grade === "FAIL" ? "b-fail" : p.cad_grade === "WARN" ? "b-warn" : "b-pass";
        add(cls, `CAD${p.cad_grade ? ` · ${p.cad_grade}` : ""}${p.revision_count > 0 ? ` · Rev #${p.revision_count}` : ""}`);
      }
      if (p.has_model) add("b-a", "3D model");
      if (p.frame_count) add("b-muted", `${p.frame_count} photo${p.frame_count === 1 ? "" : "s"}`);
      if (p.is_empty) add("b-muted", "Empty");
      return badges.join("");
    }

    function renderProjectGrid() {
      const grid = document.getElementById("projectGrid");
      const query = document.getElementById("projectSearch").value.trim().toLowerCase();
      document.getElementById("projectsCount").textContent = String(allProjects.length);
      const empties = allProjects.filter(p => p.is_empty && p.id !== currentSession?.id);
      const btnEmpty = document.getElementById("btnRemoveEmptyProjects");
      btnEmpty.hidden = Boolean(projectPick) || !empties.length;
      btnEmpty.textContent = `Remove ${empties.length} empty project${empties.length === 1 ? "" : "s"}`;

      const items = allProjects.filter(p =>
        (!projectPick || (p.has_model && p.id !== currentSession?.id))
        && (!query || p.name.toLowerCase().includes(query)));
      const emptyText = projectsLoadState === "failed" ? "Could not load your projects. Check that Studio is running, then open this list again."
        : projectsLoadState === "loading" ? "Loading projects…"
        : projectPick && !query ? "No other project has a finished 3D model yet. Scan the flipped part as a new project first."
        : allProjects.length ? "No project matches that name."
        : "No projects yet. Name one above and choose Create Project to start your first scan.";
      grid.innerHTML = items.length ? "" : `<div role="status" style="grid-column:1/-1;padding:28px 16px;text-align:center;color:var(--muted);">${emptyText}</div>`;

      for (const p of items) {
        const isOpen = p.id === currentSession?.id;
        const d = p.dimensions_mm;
        const size = d ? ` · ${[d.x, d.y, d.z].map(v => Number(v).toFixed(1)).join(" × ")} mm` : "";
        const card = document.createElement("div");
        card.className = `project-card${isOpen ? " open" : ""}`;
        card.innerHTML = `
          ${p.thumbnail_url
            ? `<img class="project-thumb" src="${escHtml(p.thumbnail_url)}" alt="" loading="lazy" />`
            : `<div class="project-thumb">${p.has_model ? "3D model ready" : "No photos yet"}</div>`}
          <div style="min-width:0;">
            <div class="project-name" title="${escHtml(p.name)}">${escHtml(p.name)}</div>
            <div style="font-size:11px;color:var(--muted);margin-top:2px;">${escHtml(formatProjectDate(p.created_at) + size)}</div>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:5px;">${projectBadges(p)}</div>
          <div style="display:flex;gap:6px;margin-top:auto;">
            <button type="button" class="sm primary" data-act="open" style="flex:1;"${isOpen && !projectPick ? " disabled" : ""}>${projectPick ? "Use This Scan" : isOpen ? "Open Now" : "Open"}</button>
            ${projectPick ? "" : `
            <button type="button" class="sm ghost" data-act="rename">Rename</button>
            <button type="button" class="sm ghost" data-act="delete" style="color:#fca5a5;">Delete</button>`}
          </div>`;
        const on = (act, label, fn) => card.querySelector(`[data-act="${act}"]`)?.addEventListener("click", (e) => withButtonBusy(e.currentTarget, label, fn));
        on("open", "Opening…", async () => {
          if (projectPick) { projectPick(p); closeProjects(); }
          else if (await openProject(p.id)) closeProjects();
        });
        on("rename", "Renaming…", () => renameProject(p));
        on("delete", "Deleting…", () => deleteProjects([p], `Delete "${p.name}" with all its photos, 3D models and CAD files? This cannot be undone.`));
        grid.appendChild(card);
      }
    }

    async function renameProject(p) {
      const name = (window.prompt("Project name", p.name) || "").trim();
      if (!name || name === p.name) return;
      if (!await projectRequest(`/api/sessions/${encodeURIComponent(p.id)}/settings`, { name })) return;
      await fetchProjects();
      renderProjectGrid();
    }

    async function deleteProjects(list, question) {
      if (!window.confirm(question)) return;
      for (const p of list) {
        const res = await fetch(`/api/sessions/${encodeURIComponent(p.id)}`, { method: "DELETE" });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          showToast("Delete failed", err.detail || `HTTP ${res.status}`, "error");
          break;
        }
        if (p.id === currentSession?.id) {
          disconnectStudioWS();
          await openCurrentOrLatestProject();
        }
      }
      await fetchProjects();
      renderProjectGrid();
    }

    document.getElementById("btnProjects").addEventListener("click", () => openProjects());
    document.getElementById("btnNewProject").addEventListener("click", (e) => {
      if (preflightModalRef) {
        preflightModalRef.open({ mode: "new_project", focusField: "partName", triggerEl: e.currentTarget });
      } else {
        openProjects({ focusNew: true });
      }
    });
    document.getElementById("btnProjectsNewSetup")?.addEventListener("click", (e) => {
      const typedName = String(document.getElementById("newProjectName")?.value || "").trim();
      closeProjects();
      preflightModalRef?.open({
        mode: "new_project",
        focusField: typedName ? "surface" : "partName",
        initialProjectName: typedName,
        triggerEl: e.currentTarget,
      });
    });
    document.getElementById("btnCloseProjects").addEventListener("click", closeProjects);
    projectsModal.addEventListener("click", (e) => { if (e.target === projectsModal) closeProjects(); });
    document.getElementById("projectSearch").addEventListener("input", renderProjectGrid);
    document.getElementById("btnRemoveEmptyProjects").addEventListener("click", () => {
      const empties = allProjects.filter(p => p.is_empty && p.id !== currentSession?.id);
      deleteProjects(empties, `Remove ${empties.length} project${empties.length === 1 ? "" : "s"} with no photos, models or files?\n\n${empties.map(p => p.name).join("\n")}`);
    });
    newProjectForm.addEventListener("submit", (e) => {
      e.preventDefault();
      withButtonBusy(document.getElementById("btnCreateProject"), "Creating…", async () => {
        const nameInput = document.getElementById("newProjectName");
        if (!await createProject(nameInput.value, document.getElementById("newMatPreset").value)) return;
        nameInput.value = "";
        closeProjects();
        switchTab("scan");
      });
    });

    // The second scan for a top + bottom merge. Chosen per merge, never part of the open project.
    let flipProjectId = null;
    let flipProjectObj = null;
    function chooseFlipProject(p) {
      flipProjectId = p?.id || null;
      flipProjectObj = p || null;
      if (typeof dualPassFlow !== "undefined" && dualPassFlow) {
        dualPassFlow.syncFromSession(currentSession, flipProjectObj);
      } else {
        document.getElementById("btnChooseFlip").textContent = p ? `Pass 2: ${p.name}` : "Choose Pass 2 Scan…";
      }
    }
    document.getElementById("btnChooseFlip").addEventListener("click", () => openProjects({ onPick: chooseFlipProject }));

    document.getElementById("btnApplyCaliper").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Saving…", async () => {
      if (!currentSession) return;
      const val = Number(document.getElementById("caliperInput").value);
      if (!val || val < 20) {
        showToast("Invalid caliper measurement", "Enter the printed calibration bar in mm (e.g. 99.8).", "warn");
        return;
      }
      const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/settings`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ measured_caliper_mm: val }),
      });
      if (!res.ok) { showToast("Calibration failed", `HTTP ${res.status}`, "error"); return; }
      renderSession(await res.json());
      showToast("Printer scale calibrated", `Applied ${val} mm caliper measurement.`, "ok");
    }));

    async function handleImport(files, role, deviceName) {
      if (!currentSession || !files?.length) return;
      const form = new FormData();
      form.append("camera_role", role);
      form.append("device_name", deviceName);
      for (const f of files) form.append("files", f);
      reconLog.textContent = `Importing ${files.length} photo(s) for ${deviceName} & analyzing ArUco poses…`;
      try {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/import-batch`, { method: "POST", body: form });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          throw new Error(err.detail || `HTTP ${res.status}`);
        }
        const out = await res.json();
        reconLog.textContent = `Imported ${out.imported_count} photo(s) (total ${out.total_frames}).`;
        showToast("Photos imported", `${out.imported_count} frame(s) analyzed.`, "ok");
        await refreshProject();
      } catch (err) {
        if (err instanceof ProjectChanged) return;
        reconLog.textContent = `Import failed: ${err.message}`;
        showToast("Import failed", err.message, "error");
      }
    }

    document.getElementById("btnImportA").addEventListener("click", () => document.getElementById("fileInputA").click());
    document.getElementById("btnImportSidebar").addEventListener("click", () => document.getElementById("fileInputA").click());
    document.getElementById("fileInputA").addEventListener("change", async (e) => {
      await handleImport(e.target.files, "single", "iPhone 48MP");
      e.target.value = "";
    });

    async function connectRig(url, btn) {
      return withButtonBusy(btn, "Connecting…", async () => {
        const res = await fetch("/api/rig/connect", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("ESP32 rig connection failed", err.detail || res.statusText, "error");
          return;
        }
        const rig = await res.json();
        renderRigState(rig, null);
        showToast("Rig connected", rig.is_simulated ? "Simulator mode active." : `Connected to ${url}`, "ok");
      });
    }
    document.getElementById("btnRigConnect").addEventListener("click", (e) =>
      connectRig(document.getElementById("rigUrlInput").value.trim() || "http://orbitscan-rig.local", e.currentTarget));
    document.getElementById("btnRigSim").addEventListener("click", (e) => connectRig("mock://simulator", e.currentTarget));

    async function jogRig(payload) {
      const res = await fetch("/api/rig/jog", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (res.ok) {
        renderRigState(await res.json(), null);
      } else if (res.status === 409) {
        const err = await res.json().catch(() => ({}));
        const detailTxt = String(err.detail || "");
        const busyConflict = /active vision|auto-scan/i.test(detailTxt);
        showToast(
          busyConflict ? "Rig Busy" : "Home Arm Required",
          detailTxt || "Click Home first to calibrate the 15° elevation switch before moving the arm.",
          "warn",
          5500
        );
      } else {
        const err = await res.json().catch(() => ({}));
        showToast("Rig jog failed", err.detail || `HTTP ${res.status}`, "error");
      }
    }
    async function probeArmDirection(triggerBtn) {
      return withButtonBusy(triggerBtn, "Probing…", async () => {
        const res = await fetch("/api/rig/jog", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ arm_probe_deg: -2.0 }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          showToast("Direction probe failed", err.detail || `HTTP ${res.status}`, "error");
          return;
        }
        renderRigState(await res.json(), null);
        showToast("Tested -2° Probe", "Arm should tilt DOWN toward the 15° switch. If it moved UP, toggle Invert Elevation Direction.", "info", 6000);
      });
    }
    document.getElementById("btnJogLeft").addEventListener("click", () => jogRig({ delta_deg: -15 }));
    document.getElementById("btnJogHome").addEventListener("click", () => jogRig({ home: true }));
    document.getElementById("btnHomeArmInline").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Homing…", () => jogRig({ home: true })));
    document.getElementById("btnConnHomeArm").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Homing…", () => jogRig({ home: true })));
    document.getElementById("btnProbeArmInline").addEventListener("click", (e) => probeArmDirection(e.currentTarget));
    document.getElementById("btnConnProbeArm").addEventListener("click", (e) => probeArmDirection(e.currentTarget));
    document.getElementById("btnJogRight").addEventListener("click", () => jogRig({ delta_deg: 15 }));
    document.getElementById("armSlider").addEventListener("input", (e) => {
      document.getElementById("armSliderVal").textContent = `${e.target.value}°`;
    });
    document.getElementById("armSlider").addEventListener("change", (e) => jogRig({ arm_deg: Number(e.target.value) }));

    let lastAutoScanStatus = null;

    function showRigStopFailedAlert(detail) {
      const banner = document.getElementById("rigStopFailedBanner");
      const detailEl = document.getElementById("rigStopFailedDetail");
      if (detailEl && detail) {
        detailEl.textContent = `STOP FAILED — CUT POWER IMMEDIATELY! (${detail})`;
      }
      if (banner) banner.style.display = "flex";
      showToast("STOP FAILED — CUT POWER!", detail || "Rig did not confirm emergency halt. Unplug power immediately!", "error", 15000);
    }

    function hideRigStopFailedAlert() {
      const banner = document.getElementById("rigStopFailedBanner");
      if (banner) banner.style.display = "none";
    }

    document.getElementById("btnDismissStopAlert")?.addEventListener("click", hideRigStopFailedAlert);

    // The screens the rig knows. Asked once per rig, because only a software update can change them.
    let rigScreens = { rig: null, list: [] };

    function renderRigScreen(rig) {
      const info = rig?.display_info || {};
      const show = (id, visible, display = "flex") => {
        const el = document.getElementById(id);
        if (el) el.style.display = visible ? display : "none";
        return el;
      };
      const badge = show("rigSideLcdBadge", Boolean(info.detected), "inline-flex");
      if (badge) {
        badge.textContent = info.title ? "Screen ✓" : "LCD 16×2";
        badge.title = info.title || "1602 text display";
      }
      show("rigLcdControlsRow", Boolean(info.detected));

      const canChoose = typeof info.screen === "string";  // Not with older rig software
      show("rigScreenRow", canChoose);
      if (!canChoose) return;
      const rigKey = `${rig.url} ${rig.fw_version || ""}`;
      if (rigScreens.rig !== rigKey) {
        rigScreens = { rig: rigKey, list: [] };
        loadRigScreens(rigKey);
      }
      const select = document.getElementById("rigScreenSelect");
      if (select && document.activeElement !== select) fillRigScreenSelect(select, info.screen);
      const privacy = document.getElementById("chkRigPrivacy");
      if (privacy) privacy.checked = info.privacy_mode !== false;
      show("rigPairingRow", Boolean(info.title) && typeof rig.pairing_allowed === "boolean");
      const pairing = document.getElementById("chkRigPairing");
      if (pairing) pairing.checked = rig.pairing_allowed === true;
    }

    function fillRigScreenSelect(select, chosen) {
      const options = [
        ["auto", "Find it automatically"],
        ...rigScreens.list.map((s) => [s.id, s.title]),
        ["off", "None, or only the small 1602 text display"],
      ];
      if (!options.some(([id]) => id === chosen)) options.push([chosen, chosen]);
      select.replaceChildren(...options.map(([id, title]) => new Option(title, id, false, id === chosen)));
    }

    async function loadRigScreens(rigKey) {
      try {
        const res = await fetch("/api/rig/screens");
        if (!res.ok) throw new Error(res.statusText);
        const { screens } = await res.json();
        if (rigScreens.rig !== rigKey) return;
        rigScreens.list = screens;
        renderRigScreen(lastRigSnapshot);
      } catch (_) {
        if (rigScreens.rig === rigKey) rigScreens.rig = null;  // Try again with the next update from the rig
      }
    }

    async function saveRigScreen(change, message, path = "/api/rig/screens") {
      try {
        const res = await fetch(path, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(change),
        });
        const out = await res.json().catch(() => ({ detail: res.statusText }));
        if (!res.ok) throw new Error(out.detail || res.statusText);
        renderRigState(out, null);
        showToast("Saved", message, "ok");
      } catch (err) {
        showToast("Not changed", err.message, "error");
        renderRigScreen(lastRigSnapshot);
      }
    }

    document.getElementById("rigScreenSelect")?.addEventListener("change", (e) => {
      const select = e.currentTarget;
      const title = select.selectedOptions[0].textContent;
      const id = select.value;
      select.blur();
      saveRigScreen({ screen: id }, `Screen: ${title}`);
    });
    document.getElementById("chkRigPrivacy")?.addEventListener("change", (e) => {
      const hide = e.currentTarget.checked;
      saveRigScreen(
        { privacy_mode: hide },
        hide ? "Choosing the Wi-Fi box at the rig shows the details for 20 seconds." : "The Wi-Fi name and address are always visible."
      );
    });
    document.getElementById("chkRigPairing")?.addEventListener("change", (e) => {
      const allow = e.currentTarget.checked;
      const message = allow ? "“Pair phone” in the menu of the rig shows a code." : "The rig no longer shows pairing codes.";
      saveRigScreen({ allow }, message, "/api/rig/pairing");
    });

    let rigLcdBacklightOn = true;
    document.getElementById("btnRigLcdBacklight")?.addEventListener("click", async () => {
      rigLcdBacklightOn = !rigLcdBacklightOn;
      const btn = document.getElementById("btnRigLcdBacklight");
      try {
        await fetch("/api/rig/display", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            line1: "OrbitScan Studio",
            line2: rigLcdBacklightOn ? "Backlight On" : "Backlight Off",
            backlight: rigLcdBacklightOn,
            ttl_s: 3.0,
          }),
        });
        if (btn) btn.textContent = rigLcdBacklightOn ? "Screen light: On" : "Screen light: Off";
      } catch (_) {}
    });
    document.getElementById("btnRigLcdTest")?.addEventListener("click", async () => {
      try {
        const res = await fetch("/api/rig/display", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ line1: "Screen works!", line2: "Hello from Studio", backlight: true, ttl_s: 5.0 }),
        });
        if (res.ok) showToast("Test sent", "Look at the screen on your rig.", "ok");
      } catch (_) {}
    });

    let autoScanStartInFlight = false;

    // rigPlan: angles and photos per turn, when the number of photos is set in the menu of the rig
    async function startMotorizedAutoScan(fromPhysicalButton = false, rigPlan = null) {
      if (!currentSession) {
        return;
      }
      if (autoScanRunning || autoScanStartInFlight || lastAutoScanStatus === "waiting_for_arm") return;
      autoScanStartInFlight = true;
      try {
        rigArmMode = (localStorage.getItem("orbitscan_rig_arm_mode") === "manual") ? "manual" : "auto";
        if (autoTimer) stopAutoBurst();
        const manualMode = rigArmMode === "manual";
        const recipe = document.getElementById("autoScanRecipe").value;
        const presets = {
          fast:    { elevation_angles: [18, 50], shots_per_ring: 18 },
          high:    { elevation_angles: [15, 30, 46, 62], shots_per_ring: 18 },
          ultra:   { elevation_angles: [18, 34, 50, 65], shots_per_ring: 24 },
          maximum: { elevation_angles: [15, 27, 39, 51, 64], shots_per_ring: 36 },
        };
        const hasPhoneConnected = Boolean(
          lastPhoneConnected || (currentSession.connected_devices && currentSession.connected_devices.length > 0)
        );
        const isSimDryRun = Boolean(lastRigSnapshot?.is_simulated && !hasPhoneConnected);
        const manualShots = Number(document.getElementById("manualArmShotsSelect")?.value) || 18;
        const useContinuousSweep = Boolean(
          !manualMode
          && activeCaptureProfile !== "photometric_4led"
          && document.getElementById("chkContinuousSweep")?.checked
          && lastRigSnapshot?.sweep_supported === true
        );
        const autoScanMaxPolys = getSelectedReconMaxPolys();
        const bodyPayload = manualMode
          ? {
              manual_arm: true,
              shots_per_ring: isSimDryRun ? 6 : manualShots,
              settle_ms: isSimDryRun ? 50 : 200,
              dry_run: isSimDryRun,
              auto_reconstruct: isSimDryRun ? false : Boolean(document.getElementById("chkAutoRecon").checked),
              auto_connect_rig: true,
              detail: document.getElementById("reconDetail").value,
              ...(autoScanMaxPolys > 0 ? { max_polys: autoScanMaxPolys } : {}),
              cpu_mode: document.getElementById("reconCpuMode")?.value || "balanced",
              preset: activeScanPresetId,
              capture_profile: activeCaptureProfile,
              surface_mode: activeSurfaceMode,
            }
          : {
              ...(isSimDryRun ? { elevation_angles: [20, 48], shots_per_ring: 6 } : (rigPlan || presets[recipe] || presets.high)),
              manual_arm: false,
              capture_mode: useContinuousSweep ? "continuous_sweep" : "stop_and_go",
              capture_profile: activeCaptureProfile,
              surface_mode: activeSurfaceMode,
              settle_ms: isSimDryRun ? 50 : 200,
              dry_run: isSimDryRun,
              auto_reconstruct: isSimDryRun ? false : Boolean(document.getElementById("chkAutoRecon").checked),
              auto_connect_rig: true,
              detail: document.getElementById("reconDetail").value,
              ...(autoScanMaxPolys > 0 ? { max_polys: autoScanMaxPolys } : {}),
              cpu_mode: document.getElementById("reconCpuMode")?.value || "balanced",
              preset: activeScanPresetId,
            };
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/auto-scan/start`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(bodyPayload),
        });
        if (!res.ok) {
          if (fromPhysicalButton && res.status === 409) return;
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Auto-Scan could not start", err.detail || res.statusText, "error");
          return;
        }
        const startOut = await res.json();
        if (startOut && startOut.status === "prescan_setup") {
          if (currentSession && startOut.prescan_setup) {
            currentSession.prescan_setup = startOut.prescan_setup;
          }
          renderPrescanSetupUI(currentSession);
          if (!fromPhysicalButton) {
            showToast(
              "AI Pre-Scan Setup Started",
              String(startOut.message || "Probing part framing, zoom, focus, and light before scanning…"),
              "ok",
            );
          }
          return;
        }
        renderRigState(null, startOut);
        if (typeof announceRunBrief === "function") announceRunBrief("360° scan");
        if (!fromPhysicalButton) {
          showToast(
            manualMode
              ? "Ring 1 · Spinning 360°"
              : (isSimDryRun ? "Simulated Motion Dry-Run Started" : "Motorized 360° Scan Started"),
            manualMode
              ? "Hands off — turntable spinning and capturing photos…"
              : (isSimDryRun
                ? "Testing 360° rig motion without an iPhone connected (dry-run)."
                : "Capturing full multi-angle orbit automatically."),
            "ok",
          );
        }
      } finally {
        autoScanStartInFlight = false;
      }
    }

    let finishManualArmInFlight = false;

    async function startNextManualArmRing() {
      if (!currentSession || autoScanRunning || lastAutoScanStatus !== "waiting_for_arm") return;
      const autoRecon = Boolean(document.getElementById("chkAutoRecon")?.checked);
      const nextBtns = [
        document.getElementById("btnManualNextRingSide"),
        document.getElementById("btnHeroManualNextRing"),
      ].filter(Boolean);
      const finBtns = [
        document.getElementById("btnManualFinishSide"),
        document.getElementById("btnHeroManualFinish"),
      ].filter(Boolean);
      nextBtns.forEach((b) => { b.disabled = true; b.textContent = "⏳ Starting Ring…"; });
      finBtns.forEach((b) => { b.disabled = true; });
      try {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/auto-scan/next-ring`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ auto_reconstruct: autoRecon }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Could not start next ring", err.detail || res.statusText, "error");
          nextBtns.forEach((b) => { b.disabled = false; });
          renderRigState(lastRigSnapshot, lastAutoScanState);
          return;
        }
        nextBtns.forEach((b) => { b.disabled = false; });
        renderRigState(null, await res.json());
      } catch (err) {
        showToast("Could not start next ring", err.message || "Network error", "error");
        nextBtns.forEach((b) => { b.disabled = false; });
        renderRigState(lastRigSnapshot, lastAutoScanState);
      }
    }

    async function finishManualArmScan(autoReconstructOverride = null) {
      if (!currentSession || lastAutoScanStatus !== "waiting_for_arm" || finishManualArmInFlight) return;
      finishManualArmInFlight = true;
      const autoRecon = autoReconstructOverride !== null
        ? Boolean(autoReconstructOverride)
        : Boolean(document.getElementById("chkAutoRecon")?.checked);
      const busyLabel = autoRecon ? "⏳ Starting Build…" : "⏳ Finishing…";
      const finBtns = [
        document.getElementById("btnManualFinishSide"),
        document.getElementById("btnHeroManualFinish"),
      ].filter(Boolean);
      const nextBtns = [
        document.getElementById("btnManualNextRingSide"),
        document.getElementById("btnHeroManualNextRing"),
      ].filter(Boolean);
      finBtns.forEach((b) => { b.disabled = true; b.textContent = busyLabel; });
      nextBtns.forEach((b) => { b.disabled = true; });
      const hadRunningJob = reconJobState.sessionId === currentSession.id && reconJobState.status === "running";
      if (autoRecon && !hadRunningJob) {
        renderJob({
          status: "running",
          stage: "staging",
          stage_detail: "Finishing scan & staging frames…",
          progress: 0.02,
          started_at: Date.now() / 1000,
          log: ["Finishing scan & launching 3D reconstruction…"],
        });
        document.getElementById("buildCard")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      try {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/auto-scan/finish`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ auto_reconstruct: autoRecon }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Could not finish scan", err.detail || res.statusText, "error");
          if (autoRecon && !hadRunningJob) resetReconMonitor();
          finBtns.forEach((b) => { b.disabled = false; });
          nextBtns.forEach((b) => { b.disabled = false; });
          renderRigState(lastRigSnapshot, lastAutoScanState);
          return;
        }
        const out = await res.json();
        finBtns.forEach((b) => { b.disabled = false; });
        nextBtns.forEach((b) => { b.disabled = false; });
        renderRigState(null, out);
        if (out.reconstruction) {
          renderJob(out.reconstruction);
        } else if (autoRecon && !hadRunningJob && reconJobState.status === "running") {
          resetReconMonitor();
        }
      } catch (err) {
        showToast("Could not finish scan", err.message || "Network error", "error");
        if (autoRecon && !hadRunningJob) resetReconMonitor();
        finBtns.forEach((b) => { b.disabled = false; });
        nextBtns.forEach((b) => { b.disabled = false; });
        renderRigState(lastRigSnapshot, lastAutoScanState);
      } finally {
        finishManualArmInFlight = false;
      }
    }

    async function stopMotorizedAutoScan() {
      if (!currentSession) return;
      try {
        const res = await fetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/auto-scan/stop`, { method: "POST" });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showRigStopFailedAlert(err.detail || `HTTP ${res.status}`);
          return;
        }
        const st = await res.json().catch(() => null);
        hideRigStopFailedAlert();
        if (st) renderRigState(null, st);
        showToast("Stopping Auto-Scan…", "Rig emergency stop confirmed — halted in place.", "warn");
      } catch (err) {
        showRigStopFailedAlert(err.message || "Network error reaching studio backend during emergency stop.");
      }
    }

    document.getElementById("rigArmModeGroup")?.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-mode]");
      if (!btn || btn.disabled) return;
      setRigArmMode(btn.dataset.mode);
    });
    document.getElementById("btnSwitchManualArmInline")?.addEventListener("click", () => {
      setRigArmMode("manual");
    });
    const manualShotsSel = document.getElementById("manualArmShotsSelect");
    if (manualShotsSel) {
      const savedShots = localStorage.getItem("orbitscan_manual_arm_shots");
      if (savedShots && ["12", "18", "24", "36"].includes(savedShots)) manualShotsSel.value = savedShots;
      manualShotsSel.addEventListener("change", () => {
        localStorage.setItem("orbitscan_manual_arm_shots", manualShotsSel.value);
      });
    }
    document.getElementById("chkAutoRecon")?.addEventListener("change", () => {
      if (lastAutoScanStatus === "waiting_for_arm") renderRigState(lastRigSnapshot, lastAutoScanState);
    });
    document.getElementById("btnManualNextRingSide")?.addEventListener("click", () => startNextManualArmRing());
    document.getElementById("btnHeroManualNextRing")?.addEventListener("click", () => startNextManualArmRing());
    document.getElementById("btnManualFinishSide")?.addEventListener("click", () => finishManualArmScan(null));
    document.getElementById("btnHeroManualFinish")?.addEventListener("click", () => finishManualArmScan(null));
    document.getElementById("btnManualFinishNoBuildSide")?.addEventListener("click", () => finishManualArmScan(false));
    document.getElementById("btnHeroManualFinishNoBuild")?.addEventListener("click", () => finishManualArmScan(false));
    document.getElementById("btnManualStopSide")?.addEventListener("click", () => stopMotorizedAutoScan());
    document.getElementById("btnHeroManualStop")?.addEventListener("click", () => stopMotorizedAutoScan());

    async function requestStartMotorizedAutoScan(triggerElOrOpts = null) {
      if (!currentSession) return;
      if (autoScanRunning || autoScanStartInFlight || lastAutoScanStatus === "waiting_for_arm") return;
      const isOptsObj = Boolean(triggerElOrOpts && typeof triggerElOrOpts === "object" && !(triggerElOrOpts instanceof Element));
      const fromPhysicalButton = isOptsObj ? Boolean(triggerElOrOpts.fromPhysicalButton) : false;
      const triggerEl = isOptsObj ? (triggerElOrOpts.triggerEl || null) : (triggerElOrOpts || null);
      const apEnabled = Boolean(
        document.getElementById("chkAutopilotEnabled")?.checked ?? currentSession.auto_pipeline?.enabled
      );
      if (apEnabled || (typeof projectNotesValue === "function" && projectNotesValue().trim())) {
        await persistAutopilotSettings(); // the scan can go straight into a CAD run, which reads the saved notes
      }
      if (!fromPhysicalButton) {
        const readiness = computeAutopilotReadiness(buildAutopilotReadinessContext(currentSession));
        const autoPipeline = {
          ...(currentSession.auto_pipeline || {}),
          enabled: apEnabled,
        };
        if (shouldOpenPreflightModal({
          autoPipeline,
          studioDefaults,
          readiness,
          fromPhysicalButton: false,
        })) {
          preflightModalRef?.open?.({ mode: "launch", triggerEl });
          return;
        }
      }
      startMotorizedAutoScan(fromPhysicalButton);
    }

    document.getElementById("btnAutoScanRecord").addEventListener("click", (e) => {
      if (autoScanRunning) stopMotorizedAutoScan();
      else requestStartMotorizedAutoScan(e.currentTarget);
    });
    document.getElementById("btnHeroMotorizedScan").addEventListener("click", (e) => {
      if (autoScanRunning) stopMotorizedAutoScan();
      else requestStartMotorizedAutoScan(e.currentTarget);
    });
    syncRigArmModeControls();

    const reconCpuModeEl = document.getElementById("reconCpuMode");
    if (reconCpuModeEl) {
      const savedCpuMode = localStorage.getItem("orbitscan_recon_cpu_mode");
      if (savedCpuMode && ["eco", "balanced", "max"].includes(savedCpuMode)) {
        reconCpuModeEl.value = savedCpuMode;
      }
      reconCpuModeEl.addEventListener("change", () => {
        localStorage.setItem("orbitscan_recon_cpu_mode", reconCpuModeEl.value);
      });
    }

    const RECON_POLY_PRESET_SET = new Set(POLY_BUDGET_PRESETS.map((p) => p.value));

    function getSelectedReconMaxPolys() {
      const sel = document.getElementById("reconPolyBudget");
      if (!sel) return 0;
      if (sel.value === "custom") {
        const inp = document.getElementById("reconPolyBudgetCustom");
        return normalizePolyBudget(inp?.value);
      }
      return normalizePolyBudget(sel.value);
    }

    function _fmtReconPolyLabel(n) {
      const num = Number(n);
      if (!Number.isFinite(num) || num <= 0) return "Auto";
      if (num >= 1_000_000) {
        const m = num / 1_000_000;
        return Number.isInteger(m) || num >= 10_000_000 ? `${m.toFixed(0)}M` : `${m.toFixed(1).replace(/\.0$/, "")}M`;
      }
      return `${Math.round(num / 1000)}K`;
    }

    function _describeTruthfulPolyImpact(baseInfo, { detail, maxPolys, hostRamGb, photoCount }) {
      const d = String(detail || "full").trim().toLowerCase();
      const mp = normalizePolyBudget(maxPolys);
      const ram = Number.isFinite(Number(hostRamGb)) && Number(hostRamGb) > 0 ? Number(hostRamGb) : 16;
      const ramGb = Math.round(ram);
      const lowRamHost = ram <= 16.5;
      const photos = Number.isFinite(Number(photoCount)) && Number(photoCount) > 0 ? Math.round(Number(photoCount)) : 0;
      const photoNote = photos >= 120 ? ` With ${photos} photos, RAM and build time scale further.` : "";
      const previewNote = "3D viewport stays smooth via an 80K-tri preview cache.";

      if (d === "raw") {
        return {
          ...baseInfo,
          tone: lowRamHost ? "danger" : "caution",
          badge: lowRamHost ? "Raw · Swap Risk" : "Raw · Uncapped",
          headline: "Raw MVS ignores any polygon cap — single-pass undecimated full scene (all ArUco markers kept).",
          speedNote: "Slowest · ~3–10 min depending on photo count.",
          resourceNote: lowRamHost
            ? `Heavy RAM/swap risk on this ${ramGb} GB Mac (use Full + 350K–2M Poly Budget for Undecimated .raw with safe image caps) · STL ~150–600+ MB.`
            : `High RAM usage on this ${ramGb} GB Mac · STL ~150–600+ MB.`,
          footnote: `${previewNote} Prefer Poly Budget (>250K) to enforce 16 GB RackMac safe image caps (3024–3600 px) and keep all platter ArUco markers for ±0.3 mm calibration.${photoNote}`,
        };
      }

      if (mp === 0) {
        const headline = d === "full"
          ? "RealityKit Full preset (~250K tris baseline) — single-pass fast build."
          : `RealityKit ${baseInfo.headline}`;
        return {
          ...baseInfo,
          tone: "info",
          headline,
          footnote: `Budgets ≤250K use RealityKit Full / .custom. Choose 350K–5M (>250K) to route to Single-Pass Undecimated RealityKit .raw (breaks the 250K .custom cap). ${previewNote}${photoNote}`,
        };
      }

      const label = _fmtReconPolyLabel(mp);
      if (mp <= 250_000) {
        return {
          ...baseInfo,
          tone: "info",
          badge: `${label} · RealityKit .custom`,
          headline: `RealityKit .custom cap at ${label} tris (single-pass · diffuse texture kept for ArUco calibration).`,
          speedNote: "Fast · ~1–2 min (similar to Full preset).",
          resourceNote: "Low-to-moderate RAM (~3–4 GB) · STL ~5–18 MB.",
          footnote: `Budgets ≤250K run single-pass RealityKit .custom / Full. Select >250K (350K–5M) to route to Single-Pass Undecimated RealityKit .raw for high density. ${previewNote}${photoNote}`,
        };
      }

      if (mp <= 500_000) {
        return {
          ...baseInfo,
          tone: "info",
          badge: `${label} · Undecimated .raw`,
          headline: `Single-Pass Undecimated RealityKit .raw targeting ${label} tris — breaks the 250K .custom cap and keeps all platter ArUco markers.`,
          speedNote: "Single-pass build · ~2–4 min (safe image caps active).",
          resourceNote: lowRamHost
            ? `Moderate RAM (~5–8 GB) on this ${ramGb} GB Mac · respects 16 GB RackMac safe image caps (3024–3600 px) · STL ~18–30 MB.`
            : `Moderate RAM (~5–8 GB) · STL ~18–30 MB.`,
          footnote: `Budgets >250K route to Single-Pass Undecimated RealityKit .raw (no 2-pass frame drift), preserving all platter ArUco markers for ±0.3 mm calibration. ${previewNote}${photoNote}`,
        };
      }

      if (mp <= 1_500_000) {
        return {
          ...baseInfo,
          tone: "caution",
          badge: `${label} · Undecimated .raw`,
          headline: `Single-Pass Undecimated RealityKit .raw targeting ${label} tris — full detail with ±0.3 mm platter calibration.`,
          speedNote: "High Density single-pass · ~3–7 min (~1.5–2.5× Full preset).",
          resourceNote: lowRamHost
            ? `Moderate-to-high RAM (~7–10 GB) on this ${ramGb} GB Mac · respects 16 GB RackMac safe image caps (3024–3600 px) · STL ~50–80 MB.`
            : `Moderate-to-high RAM (~7–10 GB) · STL ~50–80 MB.`,
          footnote: `Budgets >250K route to Single-Pass Undecimated RealityKit .raw (breaking the 250K .custom cap) while preserving all platter ArUco markers for calibration. ${previewNote}${photoNote}`,
        };
      }

      if (mp <= 3_500_000) {
        return {
          ...baseInfo,
          tone: lowRamHost ? "danger" : "caution",
          badge: `${label} · Undecimated .raw`,
          headline: `Single-Pass Undecimated RealityKit .raw targeting ${label} tris — step up gradually (350K → 1M → 2M → 3.5M).`,
          speedNote: "Ultra Dense single-pass · ~5–10 min (~2.5–4× Full preset).",
          resourceNote: lowRamHost
            ? `High RAM (~9–13 GB) & swap risk on this ${ramGb} GB Mac · 16 GB RackMac safe image caps active · STL ~100–180 MB.`
            : `High RAM (~9–13 GB) · STL ~100–180 MB.`,
          footnote: `Routes through Single-Pass Undecimated RealityKit .raw; actual density depends on photo sharpness and safe image caps. ${previewNote}${photoNote}`,
        };
      }

      return {
        ...baseInfo,
        tone: "danger",
        badge: `${label} · Experimental .raw`,
        headline: `Experimental Single-Pass Undecimated RealityKit .raw (${label} tris) — actual density is bounded by photo sharpness & safe image caps.`,
        speedNote: "Experimental Extreme · ~6–15 min (~3–8× Full preset); slower CAD-agent & slicer loads.",
        resourceNote: lowRamHost
          ? `Heavy RAM/swap risk (11–14+ GB) on this ${ramGb} GB Mac · 16 GB RackMac safe image caps enforce memory safety · STL ~200–400+ MB.`
          : `Very heavy RAM/CPU usage on this ${ramGb} GB Mac · STL ~200–400+ MB.`,
        footnote: `RealityKit .custom cannot hit multi-million budgets; budgets >250K route through Single-Pass Undecimated RealityKit .raw (platter ArUco markers preserved for ±0.3 mm calibration). ${previewNote}${photoNote}`,
      };
    }

    function renderReconPolyImpact() {
      const box = document.getElementById("reconPolyImpactBox");
      if (!box) return;
      const detail = document.getElementById("reconDetail")?.value || "full";
      const maxPolys = getSelectedReconMaxPolys();
      const ramMb = Number(systemNetInfo?.host_resources?.ram_total_mb || 0);
      const hostRamGb = ramMb > 0 ? ramMb / 1024 : 16;
      const photoCount = Array.isArray(currentSession?.frames) ? currentSession.frames.length : 0;
      const baseInfo = describePolyBudgetImpact({ detail, maxPolys, hostRamGb, photoCount });
      const info = _describeTruthfulPolyImpact(baseInfo, { detail, maxPolys, hostRamGb, photoCount });

      box.className = `recon-poly-impact tone-${info.tone}`;
      const badgeCls = info.tone === "danger" ? "b-reject" : info.tone === "caution" ? "b-warn" : "b-info";
      const head = el("div", { className: "recon-poly-impact-head" }, [
        el("span", { className: `badge ${badgeCls}`, text: info.badge }),
        el("span", { text: info.headline }),
      ]);
      const meta = el("div", {
        className: "recon-poly-impact-meta",
        text: `${info.speedNote} · ${info.resourceNote}`,
      });
      const foot = el("div", {
        className: "recon-poly-impact-foot",
        text: info.footnote,
      });
      box.replaceChildren(head, meta, foot);
    }

    function applyReconMaxPolysToUi(val, { persist = false } = {}) {
      const sel = document.getElementById("reconPolyBudget");
      const inp = document.getElementById("reconPolyBudgetCustom");
      if (!sel) return;
      const norm = normalizePolyBudget(val);
      if (RECON_POLY_PRESET_SET.has(norm)) {
        sel.value = String(norm);
        if (inp) inp.hidden = true;
      } else {
        sel.value = "custom";
        if (inp) {
          inp.hidden = false;
          inp.value = String(norm);
        }
      }
      if (persist) {
        try { localStorage.setItem("orbitscan_recon_max_polys", String(norm)); } catch (_) {}
      }
      renderReconPolyImpact();
    }

    (() => {
      const sel = document.getElementById("reconPolyBudget");
      const inp = document.getElementById("reconPolyBudgetCustom");
      if (!sel) return;
      try {
        const saved = normalizePolyBudget(localStorage.getItem("orbitscan_recon_max_polys"));
        applyReconMaxPolysToUi(saved, { persist: false });
      } catch (_) {
        renderReconPolyImpact();
      }
      sel.addEventListener("change", () => {
        const isCustom = sel.value === "custom";
        if (inp) {
          inp.hidden = !isCustom;
          if (isCustom && !normalizePolyBudget(inp.value)) inp.value = "1500000";
          if (isCustom) inp.focus?.();
        }
        const chosen = getSelectedReconMaxPolys();
        try { localStorage.setItem("orbitscan_recon_max_polys", String(chosen)); } catch (_) {}
        renderReconPolyImpact();
        if (currentSession?.auto_pipeline?.enabled) persistAutopilotSettings();
      });
      inp?.addEventListener("input", () => {
        renderReconPolyImpact();
      });
      inp?.addEventListener("change", () => {
        const norm = normalizePolyBudget(inp.value);
        if (norm > 0) inp.value = String(norm);
        try { localStorage.setItem("orbitscan_recon_max_polys", String(norm)); } catch (_) {}
        renderReconPolyImpact();
        if (currentSession?.auto_pipeline?.enabled) persistAutopilotSettings();
      });
    })();

    async function startReconstructionWithDetail(detailOverride = null) {
      if (!currentSession) return;
      const detail = detailOverride || document.getElementById("reconDetail").value;
      const maxPolys = getSelectedReconMaxPolys();
      const cpuMode = document.getElementById("reconCpuMode")?.value || "balanced";
      if (detailOverride) {
        document.getElementById("reconDetail").value = detailOverride;
      }
      renderReconPolyImpact();
      const reconBtn = document.getElementById("btnReconstruct");
      const hadRunningJob = reconJobState.sessionId === currentSession.id && reconJobState.status === "running";
      if (reconBtn) reconBtn.disabled = true;
      reconJobState.maxProgressPct = 0;
      reconJobState.startedAtMs = Date.now();
      reconJobState.status = "idle";
      if (!hadRunningJob) {
        renderJob({
          status: "running",
          stage: "staging",
          stage_detail: "Starting 3D build & staging frames…",
          progress: 0.02,
          started_at: Date.now() / 1000,
          log: [`Starting 3D reconstruction (${detail}${maxPolys > 0 && detail !== "raw" ? `, max_polys=${maxPolys.toLocaleString()}` : ""}, CPU: ${cpuMode})…`],
        });
        document.getElementById("buildCard")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      try {
        const apEnabled = Boolean(
          document.getElementById("chkAutopilotEnabled")?.checked ?? currentSession.auto_pipeline?.enabled
        );
        if (apEnabled || (typeof projectNotesValue === "function" && projectNotesValue().trim())) {
          await persistAutopilotSettings();
        }
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/reconstruct`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            engine: document.getElementById("reconEngine").value,
            detail,
            ...(maxPolys > 0 ? { max_polys: maxPolys } : {}),
            cpu_mode: cpuMode,
            preset: activeScanPresetId,
            z_crop_mm: Number(document.getElementById("zCropMm").value) || 0.45,
            use_lens_undistort: document.getElementById("chkLensUndistort").checked,
          }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          if (!handleCheckpointBlockedResponse(res, err)) {
            showToast("Reconstruction failed to start", err.detail || res.statusText, "error");
          }
          if (!hadRunningJob) resetReconMonitor();
          if (reconBtn) reconBtn.disabled = false;
          return;
        }
        renderJob(await res.json());
        if (typeof announceRunBrief === "function") announceRunBrief("3D mesh build");
        showToast("3D Reconstruction started", `Building calibrated millimeter mesh (${detail}, CPU: ${cpuMode})…`, "info");
      } catch (err) {
        showToast("Reconstruction failed to start", err.message || "Network error", "error");
        if (!hadRunningJob) resetReconMonitor();
        if (reconBtn) reconBtn.disabled = false;
      }
    }

    document.getElementById("btnReconstruct").addEventListener("click", () => startReconstructionWithDetail());

    document.getElementById("btnRetryBalancedRecon").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Retrying…", () => startReconstructionWithDetail("medium")));

    document.getElementById("btnCancelRecon").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Cancelling…", async () => {
      if (!currentSession) return;
      const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/reconstruct/cancel`, {
        method: "POST",
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Cancel failed", err.detail || res.statusText, "error");
        return;
      }
      const data = await res.json().catch(() => null);
      if (data && (data.job || data.status)) {
        renderJob(data.job || data);
      }
      showToast("Build cancelled", "You can adjust detail or retry with Balanced (Medium) anytime.", "warn");
    }));

    // Browser Notifications, Chime Toggle & 1-Click Handheld Rescale Handlers
    document.getElementById("btnEnableBrowserNotif")?.addEventListener("click", requestBrowserNotificationPermission);
    document.getElementById("btnModalEnableBrowserNotif")?.addEventListener("click", requestBrowserNotificationPermission);
    document.getElementById("btnToggleReconChime")?.addEventListener("click", () => {
      setReconChimeMuted(!reconChimeMuted);
      showToast(reconChimeMuted ? "Completion chime muted" : "Completion chime enabled", "Browser and macOS alerts remain configurable anytime.", "info", 2800);
    });
    document.getElementById("notifChimeEnabled")?.addEventListener("change", (e) => {
      setReconChimeMuted(!e.currentTarget.checked);
    });
    document.getElementById("btnDismissReconDone")?.addEventListener("click", () => {
      document.getElementById("reconDoneBanner")?.classList.remove("show");
    });
    document.getElementById("btnJumpToRescale")?.addEventListener("click", () => {
      const card = document.getElementById("uncalibratedRescaleCard");
      const inp = document.getElementById("rescaleKnownMm");
      if (card) card.scrollIntoView({ behavior: "smooth", block: "center" });
      if (inp) setTimeout(() => inp.focus(), 220);
    });
    document.getElementById("btnApplyRescale")?.addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Rescaling…", async () => {
      if (!currentSession) return;
      const rawVal = Number(document.getElementById("rescaleKnownMm").value);
      if (!Number.isFinite(rawVal) || rawVal <= 0 || rawVal > 10000) {
        showToast("Enter a valid dimension", "Provide a positive real-world measurement in millimeters (e.g. 120.5).", "warn");
        return;
      }
      const axis = document.getElementById("rescaleAxisSelect")?.value || "longest";
      const payload = { known_dimension_mm: rawVal, axis };
      const useCaliper = document.getElementById("chkUseCaliperSpan")?.checked;
      if (useCaliper && Number.isFinite(lastMeasuredCaliperMm) && lastMeasuredCaliperMm > 0) {
        payload.measured_mm = Number(lastMeasuredCaliperMm.toFixed(3));
      }
      const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/rescale`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Rescale failed", err.detail || `HTTP ${res.status}`, "error");
        return;
      }
      const out = await res.json();
      const updatedMet = out.metrology || out;
      if (updatedMet && updatedMet.dimensions_mm) {
        showNewMetrology(updatedMet);
      } else {
        await refreshProject();
      }
      document.getElementById("rescaleKnownMm").value = "";
      const dims = updatedMet?.dimensions_mm || out.dimensions_mm;
      const dimTxt = dims ? `${dims.x} × ${dims.y} × ${dims.z} mm` : "Exact mm scale applied";
      const sfTxt = out.scale_factor != null ? ` (${Number(out.scale_factor).toFixed(4)}×)` : "";
      const staleNote = out.invalidated_derived_files ? " Stale derived STLs were cleared." : "";
      showToast("Scale Calibrated ✓", `${dimTxt}${sfTxt}. STL updated and reloaded.${staleNote}`, "ok", 6500);
    }));

    // Pro Tools Handlers
    document.getElementById("btnCalibrateLens").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Calibrating…", async () => {
      if (!currentSession) return;
      document.getElementById("proStatusBadge").textContent = "Calibrating lens…";
      const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/calibrate-lens`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Lens calibration failed", err.detail || res.statusText, "error");
        document.getElementById("proStatusBadge").textContent = "Error";
        return;
      }
      document.getElementById("proStatusBadge").textContent = "Lens calibrated";
      showToast("Lens calibrated", "Intrinsics & distortion profile saved.", "ok");
      await refreshProject();
    }));

    document.getElementById("btnUploadFocusBracket").addEventListener("click", () => document.getElementById("fileInputBracket").click());
    document.getElementById("fileInputBracket").addEventListener("change", async (e) => {
      if (!currentSession || !e.target.files?.length) return;
      const form = new FormData();
      form.append("camera_role", "single");
      for (const f of e.target.files) form.append("files", f);
      document.getElementById("proStatusBadge").textContent = `Focus-stacking ${e.target.files.length} planes…`;
      const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/upload-focus-bracket`, { method: "POST", body: form });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Focus stack failed", err.detail || res.statusText, "error");
      } else {
        const out = await res.json();
        document.getElementById("proStatusBadge").textContent = `Stacked (${out.focus_stack?.sharpness_gain}× gain)`;
        showToast("Focus stack fused", `Sharpness gain: ${out.focus_stack?.sharpness_gain}×`, "ok");
        await refreshProject();
      }
      e.target.value = "";
    });

    document.querySelectorAll(".led-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        const mode = btn.getAttribute("data-led");
        const body = mode === "all" ? { all: true } : (mode === "off" ? { all: false } : { index: Number(mode) });
        const res = await fetch("/api/rig/leds", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("LED control unavailable", err.detail || "Connect ESP32 rig (or Simulator) first.", "warn");
        } else {
          renderRigState(await res.json(), null);
        }
      });
    });

    document.getElementById("btnPhotometricStereo").addEventListener("click", () => document.getElementById("fileInputPS").click());
    document.getElementById("fileInputPS").addEventListener("change", async (e) => {
      if (!currentSession || !e.target.files?.length) return;
      const form = new FormData();
      for (const f of e.target.files) form.append("files", f);
      document.getElementById("proStatusBadge").textContent = "Solving 4-LED normals…";
      const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/photometric-stereo`, { method: "POST", body: form });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Photometric stereo failed", err.detail || res.statusText, "error");
      } else {
        document.getElementById("proStatusBadge").textContent = "Normals solved";
        showToast("Photometric stereo solved", "Normal map, diffuse albedo & relief PNG ready.", "ok");
        await refreshProject();
      }
      e.target.value = "";
    });

    document.getElementById("btnCadCleanup").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Cleaning CAD…", async () => {
      if (!currentSession) return;
      document.getElementById("proStatusBadge").textContent = "Running CAD cleanup…";
      const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/cad-cleanup`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("CAD cleanup failed", err.detail || res.statusText, "error");
        return;
      }
      const out = await res.json();
      document.getElementById("proStatusBadge").textContent = "Print-Ready CAD STL built";
      showToast("CAD cleanup complete", `${out.holes_rebored || 0} holes re-bored · print-ready STL saved.`, "ok");
      await refreshProject();
      if (out.download_url) loadSTLIntoViewer(out.download_url);
    }));

    document.getElementById("btnPreviewCadClean").addEventListener("click", () => {
      const url = currentSession?.cad_cleanup?.download_url;
      if (url) loadSTLIntoViewer(url);
    });

    document.getElementById("btnRevertCadClean").addEventListener("click", (e) => {
      if (!currentSession || !window.confirm("Remove the cleaned version and revert to the original scan? You can run CAD Cleanup again any time.")) return;
      return withButtonBusy(e.currentTarget, "Reverting…", async () => {
        try {
          const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/cad-cleanup`, { method: "DELETE" });
          if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            showToast("Couldn't revert the cleanup", typeof err.detail === "string" ? err.detail : `HTTP ${res.status}`, "error");
            return;
          }
          document.getElementById("proStatusBadge").textContent = proStatusDefault;
          showToast("Reverted to original scan", "", "ok");
          await refreshProject();
          const scan = scanModel(currentSession);
          if (scan) loadSTLIntoViewer(scan.url);
        } catch (err) {
          if (err instanceof ProjectChanged) throw err;
          showToast("Couldn't revert the cleanup", String(err?.message || err), "error");
        }
      });
    });

    // §4 Guided 4-Step Dual-Pass Flip-Stitch Flow controller
    const dualPassFlow = createDualPassFlowController({
      getSession: () => currentSession,
      getFlipSession: () => flipProjectObj || (flipProjectId ? { id: flipProjectId, name: flipProjectId } : null),
      onSelectNewFlipProject: () => {
        openProjects();
        const nameInp = document.getElementById("newProjectName");
        if (nameInp && currentSession?.name) {
          nameInp.value = `${currentSession.name} (Underside)`;
          nameInp.focus();
        }
      },
      onRunComplete: async (out, method) => {
        document.getElementById("proStatusBadge").textContent =
          method === "joint_recon"
            ? "Joint 2-Pass Recon Ready"
            : (out.fit_warning ? `Stitched ⚠ (±${out.icp_rms_mm} mm)` : `Stitched (±${out.icp_rms_mm} mm)`);
        await refreshProject();
        const url = out.download_url || (currentSession ? `/api/sessions/${encodeURIComponent(currentSession.id)}/artifacts/stitched_full_360_mm.stl` : "");
        if (url) loadSTLIntoViewer(url);
      },
      onUndoComplete: async () => {
        document.getElementById("proStatusBadge").textContent = proStatusDefault;
        await refreshProject();
        const scan = scanModel(currentSession);
        if (scan) loadSTLIntoViewer(scan.url);
      },
      onKeep: () => {
        showToast("Merged 360° mesh kept", "Ready for inspection, CAD rebuild, or slicing.", "ok");
      },
      fetcher: (...args) => projectFetch(...args),
      toastFn: showToast,
      withButtonBusyFn: withButtonBusy,
    });
    dualPassFlow.bindEvents();

    document.getElementById("btnPreviewStitched").addEventListener("click", () => {
      if (!currentSession) return;
      loadSTLIntoViewer(`/api/sessions/${encodeURIComponent(currentSession.id)}/artifacts/stitched_full_360_mm.stl`);
    });

    async function startSameProjectFlipPass({ resetPass2 = false } = {}) {
      if (!currentSession?.id) return;
      const autoStitch = document.getElementById("chkFlipAutoStitch")?.checked ?? true;
      const mergeMode = document.getElementById("flipPassMergeMode")?.value || "auto";
      const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/flip-pass/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          auto_stitch: Boolean(autoStitch),
          merge_mode: mergeMode,
          reset_pass2: Boolean(resetPass2),
        }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Could not start Side 2", typeof err.detail === "string" ? err.detail : `HTTP ${res.status}`, "error");
        return;
      }
      const data = await res.json();
      if (data?.session) {
        renderSession(data.session);
      } else {
        await refreshProject();
      }
      document.getElementById("flipPassActiveBanner")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      showToast(
        resetPass2 ? "Side 2 reset — ready to rescan" : "Side 2 ready in this project",
        "Flip the part upside down on the mat, then capture Side 2 photos.",
        "ok",
      );
    }

    async function acknowledgePartFlip(status, userNote = "", { resumeAgent = true } = {}) {
      if (!currentSession?.id) return null;
      const sid = currentSession.id;
      try {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(sid)}/active-vision/flip-ack`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status, user_note: userNote, resume_agent: resumeAgent }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Flip confirmation failed", err.detail || res.statusText, "error");
          return null;
        }
        const out = await res.json();
        if (currentSession?.id === sid && out.flip_request) {
          currentSession.part_flip_request = out.flip_request;
          renderAiFlipRequestBanner(out.flip_request);
        }
        return out;
      } catch (err) {
        showToast("Flip confirmation failed", String(err?.message || err), "error");
        return null;
      }
    }

    document.getElementById("btnAckPartFlipped")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Confirming…", async () => {
        const out = await acknowledgePartFlip("flipped");
        if (out) {
          const msg = out.cad_job_resumed?.resumed
            ? "CAD agent automatically resumed to inspect the flipped side."
            : "Marked part as flipped — agent can now inspect the other side.";
          showToast("Flip confirmed", msg, "ok");
        }
      })
    );
    document.getElementById("btnDismissPartFlip")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Dismissing…", async () => {
        await acknowledgePartFlip("dismissed");
      })
    );
    document.getElementById("btnFlipStartPass2")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Starting Side 2…", async () => {
        await acknowledgePartFlip("flipped", "Starting full Side 2 scan", { resumeAgent: false });
        studioShellRef?.setStage?.(1);
        await startSameProjectFlipPass({ resetPass2: false });
      })
    );

    document.getElementById("btnStartFlipFromBanner")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Starting Side 2…", () => startSameProjectFlipPass({ resetPass2: false }))
    );
    document.getElementById("btnDismissFlipBanner")?.addEventListener("click", () => {
      const recBanner = document.getElementById("flipRecommendBanner");
      dismissedFlipRecKey = recBanner?.dataset?.recKey || null;
      if (recBanner) recBanner.hidden = true;
    });
    document.getElementById("btnMetrologyFlipScan")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Starting Side 2…", () => startSameProjectFlipPass({ resetPass2: false }))
    );
    document.getElementById("btnSameProjectFlipScan")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Starting Side 2…", () => startSameProjectFlipPass({ resetPass2: false }))
    );
    document.getElementById("btnFlipPassRescan")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Resetting Side 2…", () => startSameProjectFlipPass({ resetPass2: true }))
    );
    document.getElementById("btnFlipPassAutoScan")?.addEventListener("click", async () => {
      if (!currentSession?.id) return;
      await requestStartMotorizedAutoScan();
    });
    document.getElementById("btnFlipPassBuildStitch")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Starting Side 2…", async () => {
        if (!currentSession?.id) return;
        const autoStitch = document.getElementById("chkFlipAutoStitch")?.checked ?? true;
        const mergeMode = document.getElementById("flipPassMergeMode")?.value || "auto";
        const detail = document.getElementById("reconDetail")?.value || "full";
        const cpuMode = document.getElementById("reconCpuMode")?.value || "balanced";
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/reconstruct`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            engine: document.getElementById("reconEngine")?.value || "auto",
            detail,
            cpu_mode: cpuMode,
            z_crop_mm: Number(document.getElementById("zCropMm")?.value) || 0.45,
            use_lens_undistort: Boolean(document.getElementById("chkLensUndistort")?.checked),
            scan_pass: 2,
            auto_stitch: Boolean(autoStitch),
            merge_mode: mergeMode,
          }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Side 2 build failed to start", typeof err.detail === "string" ? err.detail : `HTTP ${res.status}`, "error");
          return;
        }
        renderJob(await res.json());
        await refreshProject();
        showToast(
          autoStitch ? "Building & stitching Side 2…" : "Building Side 2 model…",
          "Side 1 remains safely saved while Side 2 builds.",
          "info",
        );
      })
    );
    document.getElementById("btnFlipPassStitchNow")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Stitching 360°…", async () => {
        if (!currentSession?.id) return;
        const mergeMode = document.getElementById("flipPassMergeMode")?.value || "auto";
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/flip-pass/stitch`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ merge_mode: mergeMode, flip_pass_b: true }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("360° stitch failed", typeof err.detail === "string" ? err.detail : `HTTP ${res.status}`, "error");
          return;
        }
        const out = await res.json();
        await refreshProject();
        const url = out.download_url || `/api/sessions/${encodeURIComponent(currentSession.id)}/artifacts/stitched_full_360_mm.stl`;
        loadSTLIntoViewer(url);
        const rmsTxt = out.icp_rms_mm != null ? ` (±${out.icp_rms_mm} mm RMS)` : "";
        showToast("360° Flip Stitch Complete!", `Side 1 + Side 2 merged${rmsTxt}.`, "ok");
      })
    );
    document.getElementById("btnFlipPassCancel")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Returning…", async () => {
        if (!currentSession?.id) return;
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/flip-pass/cancel`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ discard_pass2_frames: false }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Could not return to Side 1", typeof err.detail === "string" ? err.detail : `HTTP ${res.status}`, "error");
          return;
        }
        const data = await res.json();
        if (data?.session) renderSession(data.session);
        else await refreshProject();
      })
    );
    document.getElementById("chkFlipAutoStitch")?.addEventListener("change", (e) => {
      e.currentTarget.dataset.userEdited = "1";
      const btnBuild = document.getElementById("btnFlipPassBuildStitch");
      if (btnBuild) {
        btnBuild.textContent = e.currentTarget.checked
          ? "🧩 Build & Stitch Side 2"
          : "🧩 Build Side 2 Model";
      }
    });
    document.getElementById("flipPassMergeMode")?.addEventListener("change", (e) => {
      e.currentTarget.dataset.userEdited = "1";
    });
    document.getElementById("btnFlipPassDiscard")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Discarding…", async () => {
        if (!currentSession?.id) return;
        const confirmed = window.confirm("Discard all Side 2 photos and the Side 2 mesh? Side 1 stays untouched.");
        if (!confirmed) return;
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/flip-pass/cancel`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ discard_pass2_frames: true }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Could not discard Side 2", typeof err.detail === "string" ? err.detail : `HTTP ${res.status}`, "error");
          return;
        }
        const data = await res.json();
        if (data?.session) renderSession(data.session);
        else await refreshProject();
        showToast("Side 2 discarded", "Side 1 scan and model remain intact.", "ok");
      })
    );

    // -----------------------------------------------------------------------
    // TAB 2: OPEN-SOURCE EXTENSIONS & POST-EXPORT PIPELINES
    // -----------------------------------------------------------------------
    function syncExtMeshSourceUI() {
      const sel = document.getElementById("extMeshSource");
      const hint = document.getElementById("extMeshSourceHint");
      const runBtn = document.getElementById("btnRunExtension");
      const s = currentSession;
      const cad = s ? acceptedCad(s) : null;
      const scan = s ? scanModel(s) : null;
      const hasCad = Boolean(cad);
      const hasScan = Boolean(scan);
      const hasAnyMesh = Boolean(hasCad || hasScan || s?.pipeline_handoff?.ready);

      if (sel) {
        const cadOpt = sel.querySelector('option[value="rebuilt_cad"]');
        const scanOpt = sel.querySelector('option[value="raw_scan"]');
        if (cadOpt) cadOpt.disabled = !hasCad;
        if (scanOpt) scanOpt.disabled = !hasScan;
        if ((sel.value === "rebuilt_cad" && !hasCad) || (sel.value === "raw_scan" && !hasScan)) {
          sel.value = "auto";
        }
        sel.disabled = !hasAnyMesh;
      }

      if (hint) {
        if (!hasAnyMesh) {
          hint.textContent = "No 3D mesh yet — scan or import a mesh first";
          hint.style.color = "#fbbf24";
        } else {
          const mode = sel?.value || "auto";
          const useScan = mode === "raw_scan" || (mode === "auto" && !hasCad);
          if (useScan) {
            const fname = scan?.url ? String(scan.url).split("/").pop().split("?")[0] : "calibrated_part_mm.stl";
            hint.textContent = `Using Raw Scan · ${fname}`;
          } else {
            const fname = cad?.stl_url ? String(cad.stl_url).split("/").pop().split("?")[0] : "rebuilt_cad_mm.stl";
            hint.textContent = `Using Rebuilt CAD · ${fname}`;
          }
          hint.style.color = "var(--cyan)";
        }
      }

      if (runBtn) {
        const ext = extensionsList.find(x => x.id === selectedExtId);
        const canRun = Boolean(hasAnyMesh && ext?.connected);
        runBtn.disabled = !canRun;
        runBtn.title = !hasAnyMesh
          ? "Build or import a 3D mesh first before sending to an extension"
          : (!ext?.connected ? "Start this extension first" : "Send the selected mesh to this extension");
        runBtn.textContent = !hasAnyMesh ? "→ No 3D Mesh Available" : "→ Send Mesh to Extension";
      }
    }

    document.getElementById("extMeshSource")?.addEventListener("change", syncExtMeshSourceUI);

    /** What the CAD and Extensions tabs will work on: always the open project. */
    function renderProjectSummaries() {
      if (!currentSession) {
        syncExtMeshSourceUI();
        return;
      }
      const s = currentSession;
      const cad = acceptedCad(s);
      const d = cad?.dimensions_mm || s.metrology?.dimensions_mm;
      const hasStl = Boolean(s.pipeline_handoff?.ready || scanModel(s));
      const badge = cad ? "Rebuilt CAD ready ✓" : hasStl ? "3D model ready ✓" : "No 3D model yet";
      const photos = s.frames?.length || 0;
      const html = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
          <span><b style="color:var(--text);">${escHtml(s.name)}</b> · ${photos} photo${photos === 1 ? "" : "s"}${d ? ` · <b style="color:var(--cyan);">${escHtml(`${d.x} × ${d.y} × ${d.z} mm`)}</b>` : ""}</span>
          <span class="badge ${hasStl || cad ? "b-pass" : "b-warn"}">${badge}</span>
        </div>`;
      document.getElementById("cadScanSummary").innerHTML = html;
      document.getElementById("extSessionSummary").innerHTML = html;
      syncExtMeshSourceUI();
    }

    async function fetchExtensions() {
      const chip = document.getElementById("extStatusChip");
      const pill = document.getElementById("extCountPill");
      try {
        const res = await fetch("/api/extensions");
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        extensionsList = Array.isArray(data.extensions) ? data.extensions : [];
        extensionsStudioAgent = (data.studio_agent && typeof data.studio_agent === "object") ? data.studio_agent : null;
        const connectedCount = extensionsList.filter(e => e.connected).length;

        if (pill) {
          pill.textContent = connectedCount > 0 ? `${connectedCount} live` : "0 connected";
          pill.className = "tab-pill" + (connectedCount > 0 ? " live" : "");
        }
        if (chip) {
          if (connectedCount > 0) {
            chip.className = "status-chip ok";
            chip.innerHTML = `<span class="dot-sm"></span>${connectedCount} Extension${connectedCount === 1 ? "" : "s"} Connected`;
          } else if (extensionsList.length > 0) {
            chip.className = "status-chip warn";
            chip.innerHTML = `<span class="dot-sm"></span>${extensionsList.length} Local Manifest${extensionsList.length === 1 ? "" : "s"} (Not Running)`;
          } else {
            chip.className = "status-chip";
            chip.innerHTML = `<span class="dot-sm"></span>No Extensions Configured`;
          }
        }

        if (!studioShellRef) {
          const emptyEl = document.getElementById("extEmptyState");
          const wsEl = document.getElementById("extWorkspace");
          if (emptyEl) emptyEl.style.display = connectedCount === 0 ? "flex" : "none";
          if (wsEl) wsEl.style.display = connectedCount > 0 ? "grid" : "none";
        }

        const pipeRunBtn = document.getElementById("btnPipeRun");
        if (pipeRunBtn) {
          pipeRunBtn.disabled = connectedCount === 0;
          pipeRunBtn.title = connectedCount === 0
            ? "Start at least one extension first (e.g. python extensions/run_all.py)"
            : "Run selected pipeline once on this project";
        }

        renderExtensionsList();
        syncStudioShellState();
        if (extensionsList.length > 0) {
          if (!selectedExtId || !extensionsList.some(e => e.id === selectedExtId)) {
            const firstLive = extensionsList.find(e => e.connected) || extensionsList[0];
            selectedExtId = firstLive.id;
          }
          await selectExtension(selectedExtId, false);
        }
        syncExtMeshSourceUI();
      } catch (err) {
        if (chip) {
          chip.className = "status-chip warn";
          chip.innerHTML = `<span class="dot-sm"></span>Extension Host Unavailable`;
        }
        console.warn("Failed to load extensions:", err);
      }
    }

    function renderExtensionsList() {
      const listEl = document.getElementById("extList");
      const summaryEl = document.getElementById("extListSummary");
      if (!listEl) return;
      if (summaryEl) summaryEl.textContent = `${extensionsList.length} found`;
      listEl.innerHTML = "";
      extensionsList.forEach(ext => {
        const card = document.createElement("button");
        card.type = "button";
        card.className = "ext-card" + (ext.id === selectedExtId ? " selected" : "");
        card.setAttribute("aria-pressed", ext.id === selectedExtId ? "true" : "false");
        const portLabel = ext.url ? ext.url.replace(/^https?:\/\//i, "") : "";
        card.innerHTML = `
          <div class="ext-icon">${escHtml(ext.icon || "🔌")}</div>
          <div style="flex:1;min-width:0;display:flex;flex-direction:column;gap:4px;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;">
              <span style="font-weight:700;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escHtml(ext.name || ext.id)}">${escHtml(ext.name || ext.id)}</span>
              <span class="badge ${ext.connected ? "b-pass" : "b-muted"}">${ext.connected ? "Live" : "Offline"}</span>
            </div>
            <div class="ext-desc-clamp" style="font-size:11.5px;color:var(--muted);line-height:1.38;">${escHtml(ext.description || ext.url || "HTTP extension")}</div>
            ${portLabel ? `<div style="font-size:10.5px;color:var(--cyan);font-family:ui-monospace,monospace;">${escHtml(portLabel)}</div>` : ""}
          </div>
        `;
        card.addEventListener("click", () => selectExtension(ext.id, true));
        listEl.appendChild(card);
      });
    }

    let activeExtOverridePickers = [];
    let activePipeOverridePickers = [];

    function destroyOverridePickers(list) {
      while (list.length) {
        try {
          list.pop().destroy();
        } catch (_) {}
      }
    }

    function getCurrentPartFilamentDisplay() {
      const ap = currentSession?.auto_pipeline && typeof currentSession.auto_pipeline === "object"
        ? currentSession.auto_pipeline
        : {};
      const material = String(ap.material || document.getElementById("cadMaterial")?.value || studioDefaults?.default_material || "PETG").trim() || "PETG";
      const filamentSlot = String(ap.filament_slot || "").trim();
      const activeConn = printerConnectRef?.getState?.()?.activeConnection || null;
      const trays = Array.isArray(activeConn?.synced_filaments) ? activeConn.synced_filaments : [];
      const tray = filamentSlot ? trays.find(t => t && t.slot_key === filamentSlot) || null : null;
      if (tray) {
        const slot = String(tray.slot_label || tray.slot_key || "").trim();
        const name = String(tray.filament_name || tray.material || material).trim();
        const colorName = String(tray.color_name || "").trim();
        const rawHex = String(tray.color_hex || "").trim();
        const colorHex = /^#[0-9a-fA-F]{6}$/.test(rawHex) ? rawHex.toUpperCase() : "";
        const colorPart = colorName && colorHex ? ` — ${colorName} (${colorHex})` : (colorName ? ` — ${colorName}` : "");
        return {
          material,
          filamentSlot,
          tray,
          colorHex,
          label: `${slot ? `${slot} · ` : ""}${name}${colorPart}`,
        };
      }
      return { material, filamentSlot, tray: null, colorHex: "", label: filamentSlot ? `${material} (${filamentSlot})` : material };
    }

    function isInheritedFilamentField(extId, field, currentFieldValues = {}) {
      const fname = String(field?.name || "");
      if (fname === "filament_slot") return true;
      if (fname !== "material") return false;
      const opts = Array.isArray(field?.options) ? field.options : [];
      const optTexts = opts.map(o => String(o && typeof o === "object" ? (o.label ?? o.value ?? "") : o).toLowerCase());
      const hasNonFdmOptions = optTexts.some(t => /cnc|resin|aluminum|steel|\bsls\b/.test(t));
      if (!hasNonFdmOptions) return true;
      const proc = String(currentFieldValues.process || "").trim().toLowerCase();
      return !proc || proc.includes("fdm");
    }

    function buildInheritedFilamentRow(testId) {
      const info = getCurrentPartFilamentDisplay();
      const wrap = document.createElement("div");
      wrap.className = "field";
      wrap.style.gridColumn = "1 / -1";
      wrap.dataset.testid = testId;

      const row = document.createElement("div");
      row.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 10px;border-radius:8px;border:1px solid var(--border);background:rgba(15,23,42,0.45);flex-wrap:wrap;";

      const left = document.createElement("div");
      left.style.cssText = "display:flex;align-items:center;gap:7px;min-width:0;flex:1;";

      const tag = document.createElement("span");
      tag.style.cssText = "font-size:11px;color:var(--muted);white-space:nowrap;";
      tag.textContent = "Part Filament (inherited)";
      left.appendChild(tag);

      const dot = document.createElement("span");
      dot.setAttribute("aria-hidden", "true");
      dot.dataset.partFilamentDot = "1";
      dot.style.cssText = `display:${info.colorHex ? "inline-block" : "none"};width:9px;height:9px;border-radius:50%;border:1px solid rgba(255,255,255,0.45);background-color:${info.colorHex || "#64748b"};flex-shrink:0;`;
      left.appendChild(dot);

      const valEl = document.createElement("span");
      valEl.dataset.partFilamentLabel = "1";
      valEl.style.cssText = "font-size:12px;font-weight:600;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;";
      valEl.textContent = info.label;
      left.appendChild(valEl);

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ghost sm";
      btn.style.whiteSpace = "nowrap";
      btn.textContent = "Change in Scan & Mesh";
      btn.addEventListener("click", () => studioShellRef?.openPartFilamentPicker?.());

      row.appendChild(left);
      row.appendChild(btn);
      wrap.appendChild(row);
      return wrap;
    }

    function refreshInheritedFilamentBadges() {
      const info = getCurrentPartFilamentDisplay();
      document.querySelectorAll("[data-part-filament-label='1']").forEach(node => {
        node.textContent = info.label;
      });
      document.querySelectorAll("[data-part-filament-dot='1']").forEach(node => {
        if (info.colorHex) {
          node.style.display = "inline-block";
          node.style.backgroundColor = info.colorHex;
        } else {
          node.style.display = "none";
        }
      });
    }

    function applyAgentFieldVisibility(containerEl, agentModeValue, onRevealOverride = null) {
      const showOverride = String(agentModeValue || "inherit_studio") === "custom_override";
      containerEl.querySelectorAll("[data-agent-override-wrap='1']").forEach(node => {
        node.style.display = showOverride ? "" : "none";
      });
      if (showOverride && typeof onRevealOverride === "function") onRevealOverride();
    }

    function formatStudioAgentHint() {
      if (!extensionsStudioAgent) return "Studio active agent: loaded when extensions refresh.";
      const pName = extensionsStudioAgent.provider_name || extensionsStudioAgent.ai_provider || "Not configured";
      const model = extensionsStudioAgent.model ? ` · ${extensionsStudioAgent.model}` : "";
      const isHarness = ["claude_code", "opencode", "t3_code"].includes(extensionsStudioAgent.ai_provider);
      const execNote = (isHarness && !extensionsStudioAgent.local_exec_enabled)
        ? " (local CLI exec is off — enable in AI settings or pick a direct API/Ollama override)"
        : "";
      return `Inherits Studio agent: ${pName}${model}${execNote}`;
    }

    async function syncBambuPrinterFilamentsFromExt(btnEl) {
      const origText = btnEl ? btnEl.textContent : "";
      if (btnEl) {
        btnEl.disabled = true;
        btnEl.textContent = "Syncing…";
      }
      const prevExtValues = collectExtensionFieldValues().values;
      try {
        const res = await fetch("/api/printers/connections/active/sync-filaments", { method: "POST" });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast("Filament sync failed", data.detail || `HTTP ${res.status}`, "error");
          return;
        }
        const count = Number(data.count || (data.filaments || []).length || 0);
        showToast(
          count > 0 ? `Synced ${count} filament${count === 1 ? "" : "s"}` : "No loaded filaments reported",
          count > 0
            ? `Loaded from ${data.connection_name || "printer"}. Dropdown updated.`
            : "Ensure spools are loaded and the printer is idle on LAN.",
          count > 0 ? "ok" : "warn"
        );
        await printerConnectRef?.refreshConnections?.();
        await fetchExtensions();
        // Restore previously typed/selected field values where still valid
        document.querySelectorAll("#extDynamicFields [data-ext-field]").forEach(ctrl => {
          const k = ctrl.dataset.extField;
          if (!(k in prevExtValues) || prevExtValues[k] == null) return;
          if (ctrl.dataset.extType === "checkbox") {
            ctrl.checked = Boolean(prevExtValues[k]);
          } else if (ctrl.tagName === "SELECT") {
            const want = String(prevExtValues[k]);
            if (Array.from(ctrl.options).some(o => o.value === want)) ctrl.value = want;
          } else {
            ctrl.value = String(prevExtValues[k]);
          }
        });
        if (activePipelineDraft) renderPipelineSteps();
      } catch (err) {
        showToast("Filament sync failed", err?.message || "Network error", "error");
      } finally {
        if (btnEl) {
          btnEl.disabled = false;
          btnEl.textContent = origText;
        }
      }
    }

    function pickDefaultMaterialForProcess(options, processVal) {
      const opts = Array.isArray(options) ? options : [];
      const proc = String(processVal || "").toLowerCase();
      const valOf = (o) => String(o && typeof o === "object" ? (o.value ?? "") : o);
      const lblOf = (o) => String(o && typeof o === "object" ? (o.label ?? o.value ?? "") : o).toLowerCase();
      if (proc.includes("cnc")) {
        const hit = opts.find(o => /cnc|aluminum|delrin|steel/.test(lblOf(o)));
        if (hit) return valOf(hit);
      } else if (proc.includes("sla") || proc.includes("resin")) {
        const hit = opts.find(o => /sla|resin/.test(lblOf(o)));
        if (hit) return valOf(hit);
      } else if (proc.includes("sls")) {
        const hit = opts.find(o => /sls|nylon|pa12/.test(lblOf(o)));
        if (hit) return valOf(hit);
      }
      return opts.length ? valOf(opts[0]) : "";
    }

    function renderExtensionFields(ext, preservedValues = null) {
      const grid = document.getElementById("extDynamicFields");
      if (!grid) return;
      destroyOverridePickers(activeExtOverridePickers);
      grid.innerHTML = "";
      const fields = Array.isArray(ext?.fields) ? ext.fields : [];
      if (!fields.length) {
        grid.style.display = "none";
        return;
      }
      grid.style.display = "grid";
      let agentModeCtrl = null;
      let aiProviderCtrl = null;
      let aiModelMountSpec = null;
      let extModelPicker = null;
      let addedInheritedFilamentRow = false;
      const defaultFieldValues = {};
      fields.forEach(f => {
        if (f && f.name) defaultFieldValues[f.name] = f.default ?? "";
      });
      const currentFieldValues = {
        ...defaultFieldValues,
        ...(preservedValues && typeof preservedValues === "object" ? preservedValues : {}),
      };
      const procLow = String(currentFieldValues.process || "").trim().toLowerCase();
      const isNonFdmProcess = Boolean(procLow) && !procLow.includes("fdm");

      const maybeInsertInheritedRow = () => {
        if (addedInheritedFilamentRow) return;
        addedInheritedFilamentRow = true;
        grid.appendChild(buildInheritedFilamentRow("ext-inherited-filament"));
      };

      fields.forEach((f, idx) => {
        const fname = String(f.name || `field_${idx}`);
        if (isNonFdmProcess && ["infill_pct", "wall_loops", "printer_bed"].includes(fname)) {
          return;
        }
        if (isInheritedFilamentField(ext?.id, f, currentFieldValues)) {
          maybeInsertInheritedRow();
          return;
        }
        const fid = `extField_${idx}_${fname.replace(/[^A-Za-z0-9_-]/g, "_")}`;
        const ftype = String(f.type || "text").toLowerCase();
        const wrap = document.createElement("div");
        wrap.className = "field";
        if (ftype === "textarea") wrap.style.gridColumn = "1 / -1";
        if (fname === "ai_provider" || fname === "ai_model") wrap.dataset.agentOverrideWrap = "1";
        const curVal = currentFieldValues[fname] !== undefined ? currentFieldValues[fname] : f.default;

        if (ftype === "checkbox") {
          const lbl = document.createElement("label");
          lbl.className = "check-pill";
          const inp = document.createElement("input");
          inp.type = "checkbox";
          inp.id = fid;
          inp.dataset.extField = fname;
          inp.dataset.extType = "checkbox";
          inp.checked = Boolean(curVal);
          lbl.appendChild(inp);
          lbl.appendChild(document.createTextNode(f.label || fname));
          wrap.appendChild(lbl);
        } else {
          const lbl = document.createElement("label");
          lbl.htmlFor = fid;
          const lblSpan = document.createElement("span");
          lblSpan.textContent = `${f.label || fname}${f.required ? " *" : ""}`;
          lbl.appendChild(lblSpan);
          wrap.appendChild(lbl);

          let ctrl;
          if (fname === "ai_provider" && ftype === "select") {
            ctrl = document.createElement("select");
            const opts = buildOverrideProviderOptions(f.options, extensionsStudioAgent, cadAgentStatus?.providers);
            opts.forEach(optMeta => {
              const opt = document.createElement("option");
              opt.value = optMeta.value;
              opt.textContent = optMeta.label;
              if (curVal != null && opt.value === String(curVal)) opt.selected = true;
              ctrl.appendChild(opt);
            });
            aiProviderCtrl = ctrl;
          } else if (ftype === "select" && Array.isArray(f.options)) {
            ctrl = document.createElement("select");
            let desiredVal = curVal != null ? String(curVal) : "";
            if (fname === "material" && isNonFdmProcess) {
              const lowDes = desiredVal.toLowerCase();
              const isGenericFdm = !desiredVal || /^(petg|pla|abs|asa|tpu|petg-cf)/.test(lowDes);
              if (isGenericFdm) {
                desiredVal = pickDefaultMaterialForProcess(f.options, currentFieldValues.process);
              }
            }
            f.options.forEach(optVal => {
              const opt = document.createElement("option");
              if (optVal && typeof optVal === "object") {
                opt.value = String(optVal.value ?? "");
                opt.textContent = String(optVal.label ?? optVal.value ?? "");
              } else {
                opt.value = String(optVal);
                opt.textContent = String(optVal);
              }
              if (desiredVal && opt.value === desiredVal) opt.selected = true;
              ctrl.appendChild(opt);
            });
          } else if (ftype === "textarea") {
            ctrl = document.createElement("textarea");
            ctrl.placeholder = f.placeholder || "";
            if (curVal != null) ctrl.value = String(curVal);
          } else {
            ctrl = document.createElement("input");
            ctrl.type = ftype === "number" ? "number" : "text";
            if (ftype === "number") ctrl.step = "any";
            ctrl.placeholder = f.placeholder || "";
            if (curVal != null) ctrl.value = String(curVal);
          }
          ctrl.id = fid;
          ctrl.dataset.extField = fname;
          ctrl.dataset.extType = ftype;
          if (f.required) ctrl.required = true;
          if (fname === "ai_model") {
            aiModelMountSpec = { wrap, lbl, ctrl };
          } else {
            wrap.appendChild(ctrl);
          }
          if (fname === "process") {
            ctrl.addEventListener("change", () => {
              const nextVals = { ...currentFieldValues, ...collectExtensionFieldValues().values, process: ctrl.value };
              renderExtensionFields(ext, nextVals);
            });
          }
          if (fname === "agent_mode") {
            agentModeCtrl = ctrl;
            const hint = document.createElement("div");
            hint.style.cssText = "font-size:11px;color:var(--muted);margin-top:3px;";
            hint.textContent = formatStudioAgentHint();
            wrap.appendChild(hint);
            ctrl.addEventListener("change", () => applyAgentFieldVisibility(
              grid,
              ctrl.value,
              () => extModelPicker?.syncForProvider({ clearStaleModel: false })
            ));
          }
        }
        grid.appendChild(wrap);
      });

      if (aiModelMountSpec) {
        extModelPicker = mountAgentOverrideModelPicker({
          doc: document,
          win: window,
          wrapEl: aiModelMountSpec.wrap,
          labelEl: aiModelMountSpec.lbl,
          inputEl: aiModelMountSpec.ctrl,
          getProviderId: () => resolveEffectiveOverrideProvider(aiProviderCtrl?.value || "", extensionsStudioAgent, cadAgentStatus?.config),
          getChoices: (provId) => modelChoicesFor(provId),
          getRecentModels: (provId) => recentModelsFor(provId),
          getDefaultModel: (provId) => defaultModelFor(provId),
          getStatusText: (provId) => describeModelDiscovery(provId, modelEntryFor(provId), ""),
          supportsDiscovery: (provId) => providerSupportsDiscovery(provId),
          needsKey: (provId) => providerNeedsKey(provId, ""),
          fetchModels: (provId, opts) => fetchProviderModels(provId, opts),
          formatLabel: (id, label) => formatModelLabel(id, label),
          onValueChange: () => {},
        });
        activeExtOverridePickers.push(extModelPicker);
        aiProviderCtrl?.addEventListener("change", () => {
          extModelPicker.syncForProvider({ clearStaleModel: true });
        });
      }

      if (agentModeCtrl) {
        applyAgentFieldVisibility(
          grid,
          agentModeCtrl.value,
          () => extModelPicker?.syncForProvider({ clearStaleModel: false })
        );
      }
    }

    async function selectExtension(extId, userClicked = false) {
      selectedExtId = extId;
      resetSelectedRemoveConfirm();
      if (userClicked) selectedExtJobId = null;
      renderExtensionsList();
      syncStudioShellState();
      const ext = extensionsList.find(e => e.id === extId);
      if (!ext) return;

      document.getElementById("extSelectedIcon").textContent = ext.icon || "🔌";
      document.getElementById("extSelectedTitle").textContent = ext.name || ext.id;
      document.getElementById("extSelectedVersion").textContent = `v${ext.version || "1.0.0"}`;
      const connBadge = document.getElementById("extSelectedConnBadge");
      connBadge.className = "badge " + (ext.connected ? "b-pass" : "b-warn");
      connBadge.textContent = ext.connected ? "Connected ✓" : "Offline";
      document.getElementById("extSelectedDesc").textContent = ext.description || (ext.url ? `Endpoint: ${ext.url}` : "");

      const standaloneLink = document.getElementById("extStandaloneLink");
      if (ext.connected && ext.standalone_url && /^https?:\/\//i.test(ext.standalone_url)) {
        standaloneLink.href = ext.standalone_url;
        standaloneLink.style.display = "inline-flex";
      } else {
        standaloneLink.style.display = "none";
      }

      const removeBtn = document.getElementById("btnRemoveSelectedExt");
      if (removeBtn) {
        removeBtn.style.display = ext.removable === false ? "none" : "inline-flex";
        removeBtn.dataset.extId = ext.id;
      }

      document.getElementById("extOfflineNotice").style.display = ext.connected ? "none" : "flex";
      if (!ext.connected) {
        const detailEl = document.getElementById("extOfflineNoticeDetail");
        const cmdEl = document.getElementById("extOfflineCmdCode");
        const isBundled = ext.bundled === true || ext.source === "official";
        const singleCmd = isBundled
          ? `.venv/bin/python extensions/run_all.py --only ${ext.id}`
          : (ext.url || "http://127.0.0.1:8560");
        if (detailEl) {
          detailEl.innerHTML = isBundled
            ? `Expected endpoint: <code>${escHtml(ext.url || "http://127.0.0.1:8530")}</code>. Start this extension (or launch all 6 via <code>extensions/run_all.py</code>), then click <b>Refresh Extensions</b>.`
            : `Expected HTTP extension endpoint: <code>${escHtml(ext.url || "not set")}</code>. Start your external/community extension server on this URL, then click <b>Refresh Extensions</b>.`;
        }
        if (cmdEl) cmdEl.textContent = singleCmd;
      }
      document.getElementById("extRunFormWrap").style.display = ext.connected ? "flex" : "none";
      document.getElementById("extJobsCard").style.display = ext.connected ? "flex" : "none";
      document.getElementById("extRunStatusMsg").textContent = "";

      if (ext.connected) {
        renderExtensionFields(ext);
        renderProjectSummaries();
        await fetchExtensionJobs(ext.id);
      }
    }

    function collectExtensionFieldValues() {
      const values = {};
      const missing = [];
      document.querySelectorAll("#extDynamicFields [data-ext-field]").forEach(el => {
        const key = el.dataset.extField;
        const t = el.dataset.extType;
        if (t === "checkbox") {
          values[key] = !!el.checked;
        } else if (t === "number") {
          const raw = el.value.trim();
          if (el.required && !raw) missing.push(key);
          values[key] = raw === "" ? null : Number(raw);
        } else {
          const raw = el.value.trim();
          if (el.required && !raw) missing.push(key);
          values[key] = raw;
        }
      });
      return { values, missing };
    }

    document.getElementById("btnRunExtension").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Sending…", async () => {
      const ext = extensionsList.find(x => x.id === selectedExtId);
      if (!ext || !ext.connected) {
        showToast("No connected extension", "Connect an extension via ORBITSCAN_EXTENSION_URLS first.", "warn");
        return;
      }
      const sid = currentSession?.id || null;
      const includePhotos = !!document.getElementById("extIncludePhotos").checked;
      const rawMeshSource = document.getElementById("extMeshSource")?.value || "auto";
      const apiMeshSource = rawMeshSource === "raw_scan" ? "scan" : rawMeshSource;
      const { values, missing } = collectExtensionFieldValues();
      if (missing.length) {
        showToast("Required fields missing", `Fill in: ${missing.join(", ")}`, "warn");
        return;
      }
      const msgEl = document.getElementById("extRunStatusMsg");
      msgEl.textContent = "Sending this project to the extension…";
      const res = await projectFetch(`/api/extensions/${encodeURIComponent(ext.id)}/run`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sid, fields: values, include_photos: includePhotos, mesh_source: apiMeshSource }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        msgEl.textContent = err.checkpoint_required
          ? (err.detail || "Checkpoint approval required before running extensions.")
          : `Error: ${err.detail || res.statusText}`;
        if (!handleCheckpointBlockedResponse(res, err)) {
          showToast("Extension run failed", err.detail || res.statusText, "error");
        }
        return;
      }
      const out = await res.json();
      msgEl.textContent = out.message || `Started job ${out.job_id || ""}`;
      showToast(`Sent to ${ext.name}`, out.message || `Job ${out.job_id || "started"}`, "ok");
      await fetchExtensionJobs(ext.id);
      if (out.job_id) await selectExtensionJob(ext.id, out.job_id);
    }));


    async function fetchExtensionJobs(extId) {
      if (!extId) return;
      const listEl = document.getElementById("extJobsList");
      const countEl = document.getElementById("extJobsCount");
      try {
        const res = await projectFetch(`/api/extensions/${encodeURIComponent(extId)}/jobs?session_id=${encodeURIComponent(currentSession?.id || "")}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        extJobs = Array.isArray(data.jobs) ? data.jobs : [];
        if (countEl) countEl.textContent = `${extJobs.length} job${extJobs.length === 1 ? "" : "s"}`;
        renderExtensionJobs(extId);
        if (extJobs.length > 0) {
          const targetId = (selectedExtJobId && extJobs.some(j => j.job_id === selectedExtJobId))
            ? selectedExtJobId
            : extJobs[0].job_id;
          await selectExtensionJob(extId, targetId);
        } else {
          selectedExtJobId = null;
          setExtJobDetail(`<div style="font-size:12.5px;color:var(--muted);padding:20px;text-align:center;">No jobs yet. Send a calibrated STL above to start your first extension job.</div>`);
        }
      } catch (err) {
        if (err instanceof ProjectChanged) return;
        if (listEl) {
          listEl.innerHTML = `<div style="font-size:12px;color:#fca5a5;padding:12px;">Could not load jobs: ${escHtml(err.message)}</div>`;
        }
      }
    }

    function renderExtensionJobs(extId) {
      const listEl = document.getElementById("extJobsList");
      if (!listEl) return;
      if (!extJobs.length) {
        listEl.innerHTML = `<div style="font-size:12.5px;color:var(--muted);padding:14px;text-align:center;">No jobs yet for this extension.</div>`;
        return;
      }
      listEl.innerHTML = "";
      extJobs.forEach(j => {
        const card = document.createElement("button");
        card.type = "button";
        card.className = "ext-job-card"
          + (j.job_id === selectedExtJobId ? " selected" : "")
          + (j.needs_reply ? " needs-reply" : "");
        card.style.cssText = "width:100%;text-align:left;color:var(--text);";
        const pct = typeof j.progress === "number" ? ` · ${Math.round(j.progress)}%` : "";
        card.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
            <span style="font-weight:700;font-size:12.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escHtml(j.title || j.job_id)}</span>
            <span class="badge ${extStatusBadgeClass(j.status)}">${escHtml(j.status || "running")}</span>
          </div>
          <div style="font-size:11px;color:var(--muted);">${escHtml(j.stage || j.message || j.job_id)}${escHtml(pct)}</div>
        `;
        card.addEventListener("click", () => selectExtensionJob(extId, j.job_id));
        listEl.appendChild(card);
      });
    }

    /**
     * Draw the job detail. The 8 s refresh comes through here too, so a reply being written keeps its
     * text, focus and cursor. Returns false when nothing changed and the buttons are still wired.
     */
    function setExtJobDetail(html, jobId = null) {
      const sameJob = jobId !== null && extDetailShown.jobId === jobId;
      if (sameJob && extDetailShown.html === html) return false;
      const before = sameJob ? document.getElementById("extReplyInput") : null;
      const height = before?.style.height || "";
      const cursor = before && document.activeElement === before
        ? [before.selectionStart, before.selectionEnd, before.selectionDirection] : null;
      extDetailShown = { jobId, html };
      document.getElementById("extJobDetail").innerHTML = html;
      const input = document.getElementById("extReplyInput");
      if (input) {
        input.value = extReplyDrafts.get(jobId) || "";
        input.style.height = height;
        input.addEventListener("input", () => extReplyDrafts.set(jobId, input.value));
        if (cursor) {
          input.focus({ preventScroll: true });
          input.setSelectionRange(...cursor);
        }
      }
      return true;
    }

    function clearExtReplyDraft(jobId) {
      extReplyDrafts.delete(jobId);
      const input = document.getElementById("extReplyInput");
      if (input && extDetailShown.jobId === jobId) input.value = "";
    }

    async function selectExtensionJob(extId, jobId) {
      selectedExtJobId = jobId;
      renderExtensionJobs(extId);
      const ext = extensionsList.find(e => e.id === extId);
      try {
        const res = await projectFetch(`/api/extensions/${encodeURIComponent(extId)}/jobs/${encodeURIComponent(jobId)}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const job = await res.json();
        if (selectedExtJobId !== jobId) return; // another job was chosen while this one loaded
        const logs = Array.isArray(job.log) ? job.log : [];
        const artifacts = Array.isArray(job.artifacts) ? job.artifacts : [];
        const questions = Array.isArray(job.open_questions) ? job.open_questions : [];
        const messages = Array.isArray(job.messages) ? job.messages : [];
        const showReply = Boolean(ext?.supports_reply || job.needs_reply || questions.length);
        const pct = typeof job.progress === "number" ? Math.max(0, Math.min(100, job.progress)) : null;

        const detailHtml = `
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;">
            <div>
              <div style="font-weight:800;font-size:14px;">${escHtml(job.title || job.job_id)}</div>
              <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">ID: <code>${escHtml(job.job_id)}</code>${job.stage ? ` · Stage: <b>${escHtml(job.stage)}</b>` : ""}</div>
            </div>
            <div class="row-auto" style="gap:8px;">
              <span class="badge ${extStatusBadgeClass(job.status)}">${escHtml(job.status || "unknown")}</span>
              ${job.external_url && /^https?:\/\//i.test(job.external_url)
                ? `<a class="link-btn sm primary" href="${escHtml(job.external_url)}" target="_blank" rel="noopener noreferrer">Open External Link ↗</a>`
                : ""}
            </div>
          </div>
          ${pct !== null ? `<div class="progress-bar"><div class="progress-fill" style="width:${pct}%;"></div></div>` : ""}
          ${job.message ? `<div style="font-size:12.5px;color:#cbd5e1;">${escHtml(job.message)}</div>` : ""}
          ${["completed", "waiting_input"].includes(job.status) ? slicerFileCardHtml(artifacts, { needsReply: job.needs_reply }) : ""}
          ${artifacts.length ? `
            <div style="display:flex;flex-direction:column;gap:7px;">
              <div class="section-kicker">Artifacts (Click to Preview)</div>
              <div class="ext-artifacts">
                ${artifacts.map(a => `
                  <span class="artifact-chip">
                    <a class="link-btn sm emerald artifact-preview-link" href="${escHtml(a.proxy_url || "#")}" data-preview-url="${escHtml(a.proxy_url || "")}" data-preview-name="${escHtml(a.name || "artifact")}" data-preview-size="${escHtml(a.size_bytes ?? "")}">
                      👁 ${escHtml(a.name || "artifact")}${a.size_bytes ? ` (${escHtml(formatBytes(a.size_bytes))})` : ""}
                    </a>
                    <a class="link-btn sm ghost artifact-dl-btn" href="${escHtml(a.proxy_url || "#")}" download="${escHtml(a.name || "artifact")}" data-dl-url="${escHtml(a.proxy_url || "")}" data-dl-name="${escHtml(a.name || "artifact")}" title="Download ${escHtml(a.name || "artifact")}" aria-label="Download ${escHtml(a.name || "artifact")}">↓</a>
                  </span>
                `).join("")}
              </div>
            </div>
          ` : ""}
          ${logs.length ? `
            <div style="display:flex;flex-direction:column;gap:6px;">
              <div class="section-kicker">Job Log</div>
              <pre class="ext-log">${escHtml(logs.join("\n"))}</pre>
            </div>
          ` : ""}
          ${showReply ? `
            <div class="ext-reply-box ${job.needs_reply ? "" : "calm"}">
              <div style="font-weight:700;font-size:12.5px;color:${job.needs_reply ? "#fbbf24" : "var(--text)"};">
                ${job.needs_reply ? "Extension Needs Your Input" : "Send Message / Reply to Extension Job"}
              </div>
              ${questions.length ? `<ul style="margin:0;padding-left:18px;font-size:12.5px;color:#fde68a;">${questions.map(q => `<li>${escHtml(q)}</li>`).join("")}</ul>` : ""}
              ${messages.length ? `<div id="extMsgListHost" class="ext-msg-list"></div>` : ""}
              ${job.needs_reply ? `
                <div class="row-auto" style="gap:8px;flex-wrap:wrap;margin-bottom:6px;">
                  <button type="button" id="btnExtApproveDecision" class="emerald sm">✓ Approve Override</button>
                  <button type="button" id="btnExtRejectDecision" class="danger sm">✕ Reject &amp; Halt</button>
                </div>
              ` : ""}
              <textarea id="extReplyInput" rows="2" aria-label="Note or reply to the extension" placeholder="Optional note or custom reply…"></textarea>
              <div class="row-auto" style="justify-content:flex-end;">
                <button type="button" id="btnSendExtReply" class="primary sm">Send Reply →</button>
              </div>
            </div>
          ` : ""}
        `;
        if (!setExtJobDetail(detailHtml, jobId)) return;

        const msgListHost = document.getElementById("extMsgListHost");
        if (msgListHost && messages.length) {
          const msgNodes = messages.slice(-8).map(m => {
            const bubble = document.createElement("div");
            bubble.className = `ext-msg${m.role === "user" ? " user" : ""}`;
            const roleEl = document.createElement("div");
            roleEl.style.cssText = "font-size:10px;font-weight:800;text-transform:uppercase;color:var(--muted);margin-bottom:2px;";
            roleEl.textContent = String(m.role || "extension");
            const bodyEl = document.createElement("div");
            bodyEl.className = "ext-msg-body";
            bodyEl.textContent = String(m.text || "");
            bubble.appendChild(roleEl);
            bubble.appendChild(bodyEl);
            return bubble;
          });
          msgListHost.replaceChildren(...msgNodes);
        }

        const sendExtDecision = async (decisionVal, btnEl) => {
          await withButtonBusy(btnEl, decisionVal === "approve" ? "Approving…" : "Rejecting…", async () => {
            const note = (document.getElementById("extReplyInput")?.value || "").trim();
            const r = await projectFetch(`/api/extensions/${encodeURIComponent(extId)}/jobs/${encodeURIComponent(jobId)}/reply`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ decision: decisionVal, message: note || decisionVal }),
            });
            if (!r.ok) {
              const err = await r.json().catch(() => ({ detail: r.statusText }));
              showToast("Decision failed", err.detail || r.statusText, "error");
              return;
            }
            showToast(
              decisionVal === "approve" ? "Override Approved ✓" : "Gate Rejected",
              decisionVal === "approve" ? "Extension job approved." : "Extension job rejected and halted.",
              decisionVal === "approve" ? "ok" : "warn",
            );
            clearExtReplyDraft(jobId);
            await selectExtensionJob(extId, jobId);
          });
        };
        document.getElementById("btnExtApproveDecision")?.addEventListener("click", (ev) => sendExtDecision("approve", ev.currentTarget));
        document.getElementById("btnExtRejectDecision")?.addEventListener("click", (ev) => sendExtDecision("reject", ev.currentTarget));

        const replyBtn = document.getElementById("btnSendExtReply");
        if (replyBtn) {
          replyBtn.addEventListener("click", (ev) => withButtonBusy(ev.currentTarget, "Sending…", async () => {
            const msg = (document.getElementById("extReplyInput")?.value || "").trim();
            if (!msg) {
              showToast("Empty reply", "Type a message before sending.", "warn");
              return;
            }
            const r = await projectFetch(`/api/extensions/${encodeURIComponent(extId)}/jobs/${encodeURIComponent(jobId)}/reply`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ message: msg }),
            });
            if (!r.ok) {
              const err = await r.json().catch(() => ({ detail: r.statusText }));
              showToast("Reply failed", err.detail || r.statusText, "error");
              return;
            }
            clearExtReplyDraft(jobId);
            showToast("Reply sent", "Extension job updated.", "ok");
            await selectExtensionJob(extId, jobId);
          }));
        }
      } catch (err) {
        // A failed refresh keeps what is already on screen, with any reply being written
        if (err instanceof ProjectChanged || selectedExtJobId !== jobId || extDetailShown.jobId === jobId) return;
        setExtJobDetail(`<div style="font-size:12.5px;color:#fca5a5;">Could not load job detail: ${escHtml(err.message)}</div>`);
      }
    }

    document.getElementById("extJobDetail")?.addEventListener("click", (ev) => {
      const previewLink = ev.target.closest?.(".artifact-preview-link");
      if (previewLink) {
        const url = previewLink.dataset.previewUrl || previewLink.getAttribute("href");
        if (url && url !== "#") {
          ev.preventDefault();
          openFilePreviewModal({
            url,
            name: previewLink.dataset.previewName || "",
            sizeBytes: previewLink.dataset.previewSize ? Number(previewLink.dataset.previewSize) : null,
          });
        }
        return;
      }
      const dlLink = ev.target.closest?.(".artifact-dl-btn");
      if (dlLink) {
        const url = dlLink.dataset.dlUrl || dlLink.getAttribute("href");
        if (url && url !== "#") {
          ev.preventDefault();
          downloadArtifactFile(url, dlLink.dataset.dlName || "");
        }
      }
    });

    document.getElementById("btnRefreshExtensions").addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Refreshing…", async () => {
        await fetchExtensions();
        await fetchPipelines();
      }));
    document.getElementById("btnRefreshExtJobs").addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Refreshing…", async () => {
        if (selectedExtId) await fetchExtensionJobs(selectedExtId);
      }));

    // -----------------------------------------------------------------------
    // EXTENSION STORE & PLUGIN MANAGER (/api/extensions/store)
    // -----------------------------------------------------------------------
    const extStoreModal = document.getElementById("extStoreModal");
    let extStoreItems = [];
    let extStoreFilter = "all";
    let extensionsStudioAgent = null;

    const EXT_CAPABILITY_LABELS = {
      can_control_printer: "🖨️ Printer Control",
      uses_ai_agent: "🤖 Uses AI Agent",
      runs_local_slicer: "🔪 Local Slicer",
      requires_network: "🌐 Network",
      modifies_files: "📁 Files",
      controls_rig: "⚙️ Rig Control",
      publishes_storefront: "🛍️ Storefront",
    };

    function applyStoreRegistryMeta(data) {
      const reg = data?.registry || {};
      const statusEl = document.getElementById("extStoreRegistryStatus");
      const toggleEl = document.getElementById("extStoreRemoteEnabled");
      const syncBtn = document.getElementById("btnSyncExtRegistry");
      const submitEl = document.getElementById("extStoreSubmitLink");
      const remoteOn = Boolean(reg.remote_enabled);
      if (toggleEl) toggleEl.checked = remoteOn;
      if (syncBtn) {
        syncBtn.disabled = !remoteOn;
        syncBtn.title = remoteOn
          ? "Sync latest curated entries from the official OrbitScan registry"
          : "Enable 'Allow Official Remote Registry' first";
      }
      if (statusEl) {
        if (reg.source === "remote_cached") {
          statusEl.textContent = `Catalog: Official Remote${reg.synced_at ? ` · synced ${reg.synced_at}` : ""}`;
          statusEl.className = "badge b-pass";
        } else if (remoteOn) {
          statusEl.textContent = "Catalog: Bundled (click Sync to update)";
          statusEl.className = "badge b-a";
        } else {
          statusEl.textContent = "Catalog: Bundled (offline-safe)";
          statusEl.className = "badge b-muted";
        }
      }
      if (submitEl && data?.submit_url && /^https:\/\//i.test(data.submit_url)) {
        submitEl.href = data.submit_url;
      }
    }

    function closeExtStoreModal() {
      closeModal(extStoreModal);
    }

    async function fetchExtStoreCatalog() {
      const badge = document.getElementById("extStoreSummaryBadge");
      const grid = document.getElementById("extStoreGrid");
      try {
        const res = await fetch("/api/extensions/store");
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        extStoreItems = Array.isArray(data.extensions) ? data.extensions : [];
        applyStoreRegistryMeta(data);
        if (badge) {
          badge.textContent = `${data.installed_count || 0} installed · ${data.connected_count || 0} live`;
          badge.className = "badge " + ((data.connected_count || 0) > 0 ? "b-pass" : "b-a");
        }
        renderExtStoreGrid();
      } catch (err) {
        if (badge) {
          badge.textContent = "Catalog unavailable";
          badge.className = "badge b-warn";
        }
        if (grid) {
          grid.innerHTML = `<div style="color:#fca5a5;font-size:13px;padding:14px;">Could not load Extension Store: ${escHtml(err.message)}</div>`;
        }
      }
    }

    async function installStoreExtension(payload, triggerBtn = null) {
      const msgEl = document.getElementById("extStoreCustomMsg");
      const run = async () => {
        const res = await fetch("/api/extensions/store/install", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json().catch(() => ({ detail: res.statusText }));
        if (!res.ok) {
          const detail = data.detail || res.statusText || "Install failed";
          if (msgEl) {
            msgEl.style.color = "#fca5a5";
            msgEl.textContent = detail;
          }
          showToast("Extension install failed", detail, "error");
          return false;
        }
        if (data.store && Array.isArray(data.store.extensions)) {
          extStoreItems = data.store.extensions;
          applyStoreRegistryMeta(data.store);
          const badge = document.getElementById("extStoreSummaryBadge");
          if (badge) {
            badge.textContent = `${data.store.installed_count || 0} installed · ${data.store.connected_count || 0} live`;
            badge.className = "badge " + ((data.store.connected_count || 0) > 0 ? "b-pass" : "b-a");
          }
        }
        renderExtStoreGrid();
        await fetchExtensions();
        await fetchPipelines();
        const liveTxt = data.connected ? "Connected live ✓" : "Added (start its HTTP server to go live)";
        if (msgEl) {
          msgEl.style.color = data.unverified_warning ? "#fbbf24" : "var(--green)";
          msgEl.textContent = data.unverified_warning
            ? `${data.id}: ${liveTxt} — ${data.unverified_warning}`
            : `${data.id}: ${liveTxt}`;
        }
        showToast("Extension added", `${data.id} — ${liveTxt}`, "ok");
        return true;
      };
      return triggerBtn ? withButtonBusy(triggerBtn, "Adding…", run) : run();
    }

    let confirmingStoreRemoveId = null;
    let confirmingSelectedRemoveId = null;

    async function removeStoreExtension(extId, label = null, triggerBtn = null) {
      const item = extStoreItems.find(x => x.id === extId) || extensionsList.find(x => x.id === extId);
      const niceName = label || item?.name || extId;

      const run = async () => {
        const res = await fetch(`/api/extensions/store/${encodeURIComponent(extId)}`, { method: "DELETE" });
        const data = await res.json().catch(() => ({ detail: res.statusText }));
        if (!res.ok) {
          showToast("Remove failed", data.detail || res.statusText, "error");
          return false;
        }
        confirmingStoreRemoveId = null;
        confirmingSelectedRemoveId = null;
        if (selectedExtId === extId) selectedExtId = null;
        if (data.store && Array.isArray(data.store.extensions)) {
          extStoreItems = data.store.extensions;
          const badge = document.getElementById("extStoreSummaryBadge");
          if (badge) {
            badge.textContent = `${data.store.installed_count || 0} installed · ${data.store.connected_count || 0} live`;
            badge.className = "badge " + ((data.store.connected_count || 0) > 0 ? "b-pass" : "b-a");
          }
        }
        renderExtStoreGrid();
        await fetchExtensions();
        await fetchPipelines();
        showToast("Extension removed", `${niceName} removed from workspace.`, "ok");
        return true;
      };
      return triggerBtn ? withButtonBusy(triggerBtn, "Removing…", run) : run();
    }

    function renderExtStoreGrid() {
      const grid = document.getElementById("extStoreGrid");
      if (!grid) return;
      const q = (document.getElementById("extStoreSearch")?.value || "").trim().toLowerCase();
      const filtered = extStoreItems.filter(item => {
        if (extStoreFilter === "official" && item.tier !== "official") return false;
        if (extStoreFilter === "community" && item.tier !== "community" && item.trust_tier !== "verified_community") return false;
        if (extStoreFilter === "custom" && item.tier !== "custom" && item.trust_tier !== "custom_unverified") return false;
        if (extStoreFilter === "installed" && !item.installed) return false;
        if (!q) return true;
        const hay = [
          item.id, item.name, item.description, item.author, item.category,
          ...(Array.isArray(item.tags) ? item.tags : []),
          ...(Array.isArray(item.capabilities) ? item.capabilities : []),
        ].join(" ").toLowerCase();
        return hay.includes(q);
      });

      if (!filtered.length) {
        grid.innerHTML = `<div style="grid-column:1/-1;text-align:center;color:var(--muted);padding:26px 12px;font-size:13px;">No extensions match this filter. Try clearing the search or connect a custom HTTP extension below.</div>`;
        return;
      }

      grid.innerHTML = "";
      filtered.forEach(item => {
        const card = document.createElement("div");
        card.className = "ext-store-card" + (item.installed ? " installed" : "");
        const trustTier = item.trust_tier || (
          item.tier === "official" ? "official" : (item.tier === "custom" ? "custom_unverified" : "verified_community")
        );
        const tierLabel = trustTier === "official"
          ? "★ Official"
          : (trustTier === "verified_community" ? "✓ Verified Community" : "⚠ Custom · Unverified");
        const tierClass = trustTier === "official" ? "b-a" : (trustTier === "verified_community" ? "b-pass" : "b-warn");
        const statusLabel = item.connected ? "● Live" : (item.installed ? "Added · Offline" : "Available");
        const statusClass = item.connected ? "b-pass" : (item.installed ? "b-warn" : "b-muted");
        const tagsHtml = (item.tags || []).slice(0, 5).map(t => `<span class="ext-store-tag">#${escHtml(t)}</span>`).join("");
        const safeRepo = item.repo_url && /^https?:\/\//i.test(item.repo_url) ? item.repo_url : null;
        const showUrlEditor = !item.installed && !item.bundled;
        const urlInputId = `storeUrl_${item.id.replace(/[^A-Za-z0-9_-]/g, "_")}`;

        card.innerHTML = `
          <div style="display:flex;flex-direction:column;gap:8px;">
            <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:8px;">
              <div style="display:flex;align-items:center;gap:9px;min-width:0;">
                <span style="font-size:22px;line-height:1;">${escHtml(item.icon || "🔌")}</span>
                <div style="min-width:0;">
                  <div style="font-weight:800;font-size:13.5px;color:var(--text);line-height:1.25;">${escHtml(item.name || item.id)}</div>
                  <div style="font-size:11px;color:var(--muted);margin-top:2px;">${escHtml(item.author || "Community")} · v${escHtml(item.version || "1.0.0")} · ${escHtml(item.license || "OSS")}</div>
                </div>
              </div>
              <div style="display:flex;flex-direction:column;align-items:flex-end;gap:4px;flex-shrink:0;">
                <span class="badge ${tierClass}">${tierLabel}</span>
                <span class="badge ${statusClass}">${statusLabel}</span>
              </div>
            </div>
            <div style="font-size:12px;color:#cbd5e1;line-height:1.45;">${escHtml(item.description || "")}</div>
            ${tagsHtml ? `<div class="ext-store-tags">${tagsHtml}</div>` : ""}
            ${showUrlEditor ? `
              <div style="display:flex;flex-direction:column;gap:4px;">
                <label for="${urlInputId}" style="font-size:11px;color:var(--muted);font-weight:600;">Extension Endpoint URL</label>
                <input id="${urlInputId}" type="url" value="${escHtml(item.default_url || "")}" placeholder="http://127.0.0.1:8560" style="font-size:11.5px;padding:6px 9px;" />
              </div>
            ` : (item.url ? `<div style="font-size:11px;color:var(--cyan);font-family:ui-monospace,monospace;word-break:break-all;">${escHtml(item.url)}</div>` : "")}
          </div>
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding-top:8px;border-top:1px solid rgba(148,163,184,0.14);">
            <div>
              ${safeRepo ? `<a class="link-btn sm" href="${escHtml(safeRepo)}" target="_blank" rel="noopener noreferrer" style="font-size:11px;padding:4px 8px;">Docs / Repo ↗</a>` : `<span style="font-size:11px;color:var(--muted);">${escHtml(item.category || "plugin")}</span>`}
            </div>
            <div class="row-auto" style="gap:6px;" data-store-actions="${escHtml(item.id)}"></div>
          </div>
        `;

        const actionsEl = card.querySelector("[data-store-actions]");
        const capsList = Array.isArray(item.capabilities) ? item.capabilities : [];
        if (capsList.length) {
          const capWrap = document.createElement("div");
          capWrap.className = "ext-store-tags";
          capWrap.style.marginTop = "2px";
          capsList.forEach(cap => {
            const chip = document.createElement("span");
            chip.className = "badge " + (cap === "can_control_printer" || cap === "controls_rig" ? "b-warn" : "b-muted");
            chip.style.fontSize = "10.5px";
            chip.textContent = EXT_CAPABILITY_LABELS[cap] || cap;
            capWrap.appendChild(chip);
          });
          card.firstElementChild?.appendChild(capWrap);
        }
        if (!item.connected && item.launch_cmd) {
          const launchRow = document.createElement("div");
          launchRow.className = "ext-store-launch-row";
          launchRow.setAttribute("data-testid", `store-launch-cmd-${item.id}`);
          const codeEl = document.createElement("code");
          codeEl.className = "ext-store-launch-code";
          codeEl.textContent = String(item.launch_cmd);
          codeEl.title = String(item.launch_cmd);
          const copyBtn = document.createElement("button");
          copyBtn.type = "button";
          copyBtn.className = "sm ghost";
          copyBtn.style.cssText = "padding:2px 7px;font-size:10.5px;min-height:24px;flex-shrink:0;";
          copyBtn.textContent = "📋 Copy";
          copyBtn.addEventListener("click", async () => {
            try {
              await navigator.clipboard.writeText(String(item.launch_cmd));
              showToast("Copied launch command", String(item.launch_cmd), "ok");
            } catch (_) {
              showToast("Launch command", String(item.launch_cmd), "info");
            }
          });
          launchRow.appendChild(codeEl);
          launchRow.appendChild(copyBtn);
          card.firstElementChild?.appendChild(launchRow);
        }
        if (item.installed) {
          if (item.removable === false) {
            const envTag = document.createElement("span");
            envTag.className = "badge b-muted";
            envTag.textContent = "Env-Managed";
            actionsEl.appendChild(envTag);
          } else if (confirmingStoreRemoveId === item.id) {
            const btnYes = document.createElement("button");
            btnYes.type = "button";
            btnYes.className = "sm danger";
            btnYes.textContent = "Confirm Remove";
            btnYes.addEventListener("click", () => removeStoreExtension(item.id, item.name, btnYes));
            const btnNo = document.createElement("button");
            btnNo.type = "button";
            btnNo.className = "sm ghost";
            btnNo.textContent = "Cancel";
            btnNo.addEventListener("click", () => {
              confirmingStoreRemoveId = null;
              renderExtStoreGrid();
            });
            actionsEl.appendChild(btnYes);
            actionsEl.appendChild(btnNo);
          } else {
            const btnRem = document.createElement("button");
            btnRem.type = "button";
            btnRem.className = "sm danger";
            btnRem.textContent = "🗑 Remove";
            btnRem.addEventListener("click", () => {
              confirmingStoreRemoveId = item.id;
              renderExtStoreGrid();
            });
            actionsEl.appendChild(btnRem);
          }
        } else {
          const btnAdd = document.createElement("button");
          btnAdd.type = "button";
          btnAdd.className = "sm primary";
          btnAdd.textContent = item.bundled ? "+ Add Back" : "+ Add Extension";
          btnAdd.addEventListener("click", () => {
            const payload = { id: item.id };
            if (showUrlEditor) {
              const urlVal = card.querySelector(`#${CSS.escape(urlInputId)}`)?.value?.trim();
              if (urlVal) payload.url = urlVal;
            }
            installStoreExtension(payload, btnAdd);
          });
          actionsEl.appendChild(btnAdd);
        }
        grid.appendChild(card);
      });
    }

    async function openExtStoreModal() {
      openModal(extStoreModal, closeExtStoreModal);
      const msgEl = document.getElementById("extStoreCustomMsg");
      if (msgEl) msgEl.textContent = "";
      await fetchExtStoreCatalog();
      document.getElementById("extStoreSearch")?.focus();
    }

    document.getElementById("btnOpenExtStore")?.addEventListener("click", openExtStoreModal);
    document.getElementById("btnEmptyOpenExtStore")?.addEventListener("click", openExtStoreModal);
    document.getElementById("btnSidebarOpenExtStore")?.addEventListener("click", openExtStoreModal);
    document.getElementById("btnCloseExtStore")?.addEventListener("click", closeExtStoreModal);
    document.getElementById("btnRefreshExtStore")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Refreshing…", fetchExtStoreCatalog));
    document.getElementById("extStoreRemoteEnabled")?.addEventListener("change", async (e) => {
      const checked = Boolean(e.currentTarget.checked);
      try {
        const res = await fetch("/api/extensions/store/settings", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ remote_registry_enabled: checked }),
        });
        const data = await res.json().catch(() => ({ detail: res.statusText }));
        if (!res.ok) throw new Error(data.detail || res.statusText);
        if (data.store && Array.isArray(data.store.extensions)) {
          extStoreItems = data.store.extensions;
          applyStoreRegistryMeta(data.store);
          renderExtStoreGrid();
        }
        showToast(
          "Registry preference saved",
          checked ? "Official remote registry enabled (click Sync to fetch updates)." : "Switched to offline-safe bundled catalog.",
          "ok"
        );
      } catch (err) {
        showToast("Settings update failed", err.message, "error");
        e.currentTarget.checked = !checked;
      }
    });
    document.getElementById("btnSyncExtRegistry")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Syncing…", async () => {
        try {
          const res = await fetch("/api/extensions/store/sync", { method: "POST" });
          const data = await res.json().catch(() => ({ detail: res.statusText }));
          if (!res.ok) throw new Error(data.detail || res.statusText);
          if (data.store && Array.isArray(data.store.extensions)) {
            extStoreItems = data.store.extensions;
            applyStoreRegistryMeta(data.store);
            const badge = document.getElementById("extStoreSummaryBadge");
            if (badge) {
              badge.textContent = `${data.store.installed_count || 0} installed · ${data.store.connected_count || 0} live`;
              badge.className = "badge " + ((data.store.connected_count || 0) > 0 ? "b-pass" : "b-a");
            }
            renderExtStoreGrid();
          }
          showToast(
            data.not_modified ? "Registry up to date" : "Official registry synced",
            `${data.entry_count || 0} curated entries verified.`,
            "ok"
          );
        } catch (err) {
          showToast("Registry sync failed", err.message, "error");
        }
      }));
    extStoreModal?.addEventListener("click", (e) => {
      if (e.target === extStoreModal) closeExtStoreModal();
    });
    document.getElementById("extStoreSearch")?.addEventListener("input", renderExtStoreGrid);
    document.querySelectorAll("#extStoreFilters button").forEach(btn => {
      btn.addEventListener("click", () => {
        extStoreFilter = btn.dataset.storeFilter || "all";
        document.querySelectorAll("#extStoreFilters button").forEach(b => {
          b.className = b === btn ? "sm primary" : "sm ghost";
        });
        renderExtStoreGrid();
        if (extStoreFilter === "custom") {
          const box = document.getElementById("extStoreCustomBox");
          const urlInput = document.getElementById("extStoreCustomUrl");
          box?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
          setTimeout(() => urlInput?.focus?.(), 40);
        }
      });
    });
    document.getElementById("btnExtStoreInstallCustom")?.addEventListener("click", async (e) => {
      const urlInput = document.getElementById("extStoreCustomUrl");
      const nameInput = document.getElementById("extStoreCustomName");
      const msgEl = document.getElementById("extStoreCustomMsg");
      const url = (urlInput?.value || "").trim();
      const name = (nameInput?.value || "").trim();
      if (!url) {
        if (msgEl) {
          msgEl.style.color = "#fbbf24";
          msgEl.textContent = "Enter an http:// or https:// URL for your extension server.";
        }
        urlInput?.focus();
        return;
      }
      const ok = await installStoreExtension({ url, name: name || undefined }, e.currentTarget);
      if (ok && urlInput) {
        urlInput.value = "";
        if (nameInput) nameInput.value = "";
      }
    });
    function resetSelectedRemoveConfirm() {
      confirmingSelectedRemoveId = null;
      const btn = document.getElementById("btnRemoveSelectedExt");
      const cancelBtn = document.getElementById("btnRemoveSelectedExtCancel");
      if (btn) btn.textContent = "🗑 Remove";
      if (cancelBtn) cancelBtn.hidden = true;
    }

    document.getElementById("btnRemoveSelectedExtCancel")?.addEventListener("click", resetSelectedRemoveConfirm);
    document.getElementById("btnRemoveSelectedExt")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const cancelBtn = document.getElementById("btnRemoveSelectedExtCancel");
      const extId = btn.dataset.extId || selectedExtId;
      if (!extId) return;
      if (confirmingSelectedRemoveId !== extId) {
        confirmingSelectedRemoveId = extId;
        btn.textContent = "Confirm Remove?";
        if (cancelBtn) cancelBtn.hidden = false;
        return;
      }
      const ext = extensionsList.find(x => x.id === extId);
      await removeStoreExtension(extId, ext?.name || extId, btn);
      resetSelectedRemoveConfirm();
    });

    // -----------------------------------------------------------------------
    // MULTI-STEP EXTENSION PIPELINE BUILDER & RUNNER (/api/pipelines)
    // -----------------------------------------------------------------------
    function getDefaultExtensionIdForStep(fallback = "webhook-example") {
      const live = extensionsList.find(e => e.connected);
      return live?.id || extensionsList[0]?.id || fallback;
    }

    function getExtensionMeta(extId) {
      return extensionsList.find(e => e.id === extId) || null;
    }

    let activePipeStepIdx = 0;
    let pipelineDraftDirty = false;
    let confirmingPipeDeleteId = null;

    function normalizeArtifactFilterInput(raw) {
      if (Array.isArray(raw)) {
        return raw.map(s => String(s || "").trim().toLowerCase()).filter(Boolean);
      }
      return String(raw || "")
        .split(/[\s,;]+/)
        .map(s => s.trim().toLowerCase())
        .filter(Boolean)
        .map(s => (s.startsWith(".") ? s : `.${s}`));
    }

    function normalizeStepTimeoutS(raw) {
      if (raw === null || raw === undefined || raw === "") return 420;
      const n = Number(raw);
      if (!Number.isFinite(n)) return 420;
      return Math.max(5, Math.min(600, Math.round(n)));
    }

    function syncPipelineDirtyUI() {
      const saveBtn = document.getElementById("btnPipeSave");
      const statusEl = document.getElementById("pipeSaveStatus");
      if (saveBtn) {
        saveBtn.dataset.dirty = pipelineDraftDirty ? "true" : "false";
        if (!saveBtn.disabled) {
          saveBtn.replaceChildren();
          if (pipelineDraftDirty) {
            const dot = document.createElement("span");
            dot.className = "btn-dirty-dot";
            dot.setAttribute("aria-hidden", "true");
            saveBtn.appendChild(dot);
          }
          saveBtn.appendChild(document.createTextNode(pipelineDraftDirty ? "Save Pipeline*" : "Save Pipeline"));
        }
      }
      if (statusEl && pipelineDraftDirty) {
        statusEl.textContent = "Unsaved changes";
        statusEl.style.color = "#fbbf24";
      } else if (statusEl && statusEl.textContent === "Unsaved changes") {
        statusEl.textContent = "";
        statusEl.style.color = "var(--muted)";
      }
    }

    function markPipelineDraftDirty(dirty = true) {
      pipelineDraftDirty = Boolean(dirty);
      syncPipelineDirtyUI();
    }

    function resetPipeDeleteConfirm() {
      confirmingPipeDeleteId = null;
      const delBtn = document.getElementById("btnPipeDelete");
      const cancelBtn = document.getElementById("btnPipeDeleteCancel");
      if (cancelBtn) cancelBtn.hidden = true;
      if (delBtn && !delBtn.disabled) {
        delBtn.textContent = activePipelineDraft?.id ? "🗑 Delete Pipeline" : "↺ Reset Draft";
      }
    }

    function closePipeTemplatesPopover() {
      const pop = document.getElementById("pipeTemplatesPopover");
      const btn = document.getElementById("btnPipeTemplatesMenu");
      if (pop) pop.hidden = true;
      if (btn) btn.setAttribute("aria-expanded", "false");
    }

    document.getElementById("btnPipeTemplatesMenu")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const pop = document.getElementById("pipeTemplatesPopover");
      const btn = document.getElementById("btnPipeTemplatesMenu");
      if (!pop || !btn) return;
      const nextOpen = pop.hidden;
      pop.hidden = !nextOpen;
      btn.setAttribute("aria-expanded", String(nextOpen));
    });
    document.addEventListener("click", (ev) => {
      const pop = document.getElementById("pipeTemplatesPopover");
      if (!pop || pop.hidden) return;
      if (!ev.target?.closest?.(".pipe-templates-wrap")) closePipeTemplatesPopover();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") closePipeTemplatesPopover();
    });

    function humanizeOutputKey(key) {
      const raw = String(key || "").trim();
      if (!raw) return "";
      const ACRONYMS = {
        dfm: "DFM", cnc: "CNC", fdm: "FDM", sla: "SLA", sls: "SLS", stl: "STL",
        "3mf": ".3mf", dxf: "DXF", svg: "SVG", cad: "CAD", usd: "USD", mm: "mm",
        pct: "%", qty: "Qty", hr: "hr", hrs: "hrs", id: "ID", qc: "QC", ams: "AMS",
      };
      return raw
        .split(/[_\s]+/)
        .filter(Boolean)
        .map((w) => {
          const low = w.toLowerCase();
          if (ACRONYMS[low]) return ACRONYMS[low];
          return low.charAt(0).toUpperCase() + low.slice(1);
        })
        .join(" ");
    }

    function formatOutputValue(val) {
      if (typeof val === "boolean") return val ? "Yes" : "No";
      if (val && typeof val === "object") return JSON.stringify(val);
      return String(val);
    }

    function summarizePipelineStep(step, idx) {
      const bits = [];
      const f = step.fields && typeof step.fields === "object" ? step.fields : {};
      if (f.process) bits.push(String(f.process));
      if (f.material && !String(f.process || "").toLowerCase().includes("fdm")) bits.push(String(f.material));
      if (f.batch_qty) bits.push(`Qty ${f.batch_qty}`);
      if (f.action) bits.push(String(f.action).replace(/_/g, " "));
      const maps = Array.isArray(step.input_mappings) ? step.input_mappings.length : 0;
      if (maps > 0) bits.push(`${maps} mapped`);
      const af = Array.isArray(step.artifact_filter) ? step.artifact_filter : [];
      if (af.length) bits.push(`Filter: ${af.join(",")}`);
      if (idx > 0 && step.trigger_on === "prev_artifact_ready") bits.push("On Artifact");
      return bits.slice(0, 4).join(" · ") || "Click to configure step";
    }

    function makeBlankStep(index, extId = null) {
      const chosenId = extId || getDefaultExtensionIdForStep();
      const ext = getExtensionMeta(chosenId);
      const defaults = {};
      if (ext && Array.isArray(ext.fields)) {
        ext.fields.forEach(f => {
          if (f.default !== undefined) defaults[f.name] = f.default;
        });
      }
      return {
        step_id: `step_${index + 1}`,
        extension_id: chosenId,
        label: "",
        trigger_on: index === 0 ? "pipeline_start" : "prev_completed",
        artifact_filter: [],
        timeout_s: 420,
        include_session_stl: index === 0,
        include_photos: true,
        forward_upstream_artifacts: index > 0,
        promote_upstream_mesh: index > 0,
        fields: defaults,
        input_mappings: [],
      };
    }

    function makeBlankPipeline() {
      return {
        id: "",
        name: "Custom Extension Pipeline",
        description: "",
        trigger: { type: "manual" },
        steps: [makeBlankStep(0)],
      };
    }

    function applyPipelineTemplate(kind) {
      if (kind === "print-prep-bambu") {
        activePipelineDraft = {
          id: "",
          name: "CAD Delivery → Print Prep & Simulation → Bambu Auto-Print",
          description: "Auto-orient parts off visible faces, stabilize tall parts, simulate printability, and dispatch verified settings to Bambu Lab.",
          trigger: { type: "on_cad_complete" },
          steps: [
            {
              ...makeBlankStep(0, "print-prep"),
              step_id: "step_1",
              trigger_on: "pipeline_start",
              include_session_stl: true,
              include_photos: true,
              forward_upstream_artifacts: false,
              promote_upstream_mesh: false,
              fields: {
                printer_preset: "Bambu Lab H2D / H2C (325x320)",
                quality_goal: "max_quality",
                visible_faces: "auto",
                nozzle_mm: "0.4",
                simulate_print: true,
                pause_on_warn: false,
                agent_mode: "inherit_studio",
                ai_provider: "",
                ai_model: "",
              },
              input_mappings: [],
            },
            {
              ...makeBlankStep(1, "bambu-studio"),
              step_id: "step_2",
              trigger_on: "prev_artifact_ready",
              artifact_filter: [".3mf", ".stl"],
              include_session_stl: false,
              forward_upstream_artifacts: true,
              promote_upstream_mesh: true,
              fields: { slicer: "auto", filament_slot: "auto_match", action: "upload_and_print", printer_preset: "Bambu Lab H2D / H2C (325x320)", bed_clear_confirmed: false },
              input_mappings: [
                { source: "prev.outputs.material", target_field: "material", mode: "field" },
                { source: "prev.outputs.nozzle_mm", target_field: "nozzle_mm", mode: "field" },
                { source: "prev.outputs.layer_height_mm", target_field: "layer_height_mm", mode: "field" },
                { source: "prev.outputs.walls", target_field: "walls", mode: "field" },
                { source: "prev.outputs.infill_pct", target_field: "infill_pct", mode: "field" },
                { source: "prev.outputs.infill_pattern", target_field: "infill_pattern", mode: "field" },
                { source: "prev.outputs.support_type", target_field: "support_type", mode: "field" },
                { source: "prev.outputs.brim_mm", target_field: "brim_mm", mode: "field" },
                { source: "prev.outputs.readiness_verdict", target_field: "readiness_verdict", mode: "field" },
                { source: "prev.outputs.summary_text", target_field: "notes", mode: "field" },
              ],
            },
          ],
        };
      } else if (kind === "dfm-quote-bambu") {
        activePipelineDraft = {
          id: "",
          name: "DFM Audit → Cost Quote → Bambu Slicer",
          description: "Inspect printability, calculate unit cost & margin, then stage in Bambu Studio / Slicer",
          trigger: { type: "manual" },
          steps: [
            {
              ...makeBlankStep(0, "dfm-inspector"),
              step_id: "step_1",
              trigger_on: "pipeline_start",
              include_session_stl: true,
              forward_upstream_artifacts: false,
              promote_upstream_mesh: false,
              fields: { process: "FDM 3D Printing", overhang_limit_deg: 50, min_wall_mm: 0.8, require_signoff_on_warn: false },
              input_mappings: [],
            },
            {
              ...makeBlankStep(1, "cost-estimator"),
              step_id: "step_2",
              trigger_on: "prev_artifact_ready",
              include_session_stl: false,
              forward_upstream_artifacts: true,
              promote_upstream_mesh: true,
              fields: { process: "FDM 3D Printing", material: "PETG", batch_qty: 10, target_margin_pct: 60 },
              input_mappings: [{ source: "prev.outputs.summary_text", target_field: "notes", mode: "field" }],
            },
            {
              ...makeBlankStep(2, "bambu-studio"),
              step_id: "step_3",
              trigger_on: "prev_artifact_ready",
              include_session_stl: false,
              forward_upstream_artifacts: true,
              promote_upstream_mesh: true,
              fields: { slicer: "auto", action: "open_in_slicer", material: "PETG" },
              input_mappings: [{ source: "prev.outputs.quote_summary", target_field: "notes", mode: "field" }],
            },
          ],
        };
      } else if (kind === "dfm-batch-bambu") {
        activePipelineDraft = {
          id: "",
          name: "DFM Audit → Batch Nesting (.3mf) → Bambu Slicer",
          description: "Verify DFM, nest a multi-copy production .3mf plate & Job Traveler, then open the full nested plate in Slicer",
          trigger: { type: "manual" },
          steps: [
            {
              ...makeBlankStep(0, "dfm-inspector"),
              step_id: "step_1",
              trigger_on: "pipeline_start",
              include_session_stl: true,
              forward_upstream_artifacts: false,
              promote_upstream_mesh: false,
              fields: { process: "FDM 3D Printing", overhang_limit_deg: 50, min_wall_mm: 0.8, require_signoff_on_warn: false },
              input_mappings: [],
            },
            {
              ...makeBlankStep(1, "production-batch"),
              step_id: "step_2",
              trigger_on: "prev_artifact_ready",
              include_session_stl: false,
              forward_upstream_artifacts: true,
              promote_upstream_mesh: true,
              fields: { batch_qty: 12, part_spacing_mm: 6, bed_margin_mm: 8, qc_tolerance_mm: 0.2, lot_prefix: "LOT" },
              input_mappings: [{ source: "prev.outputs.summary_text", target_field: "notes", mode: "field" }],
            },
            {
              ...makeBlankStep(2, "bambu-studio"),
              step_id: "step_3",
              trigger_on: "prev_artifact_ready",
              include_session_stl: false,
              forward_upstream_artifacts: true,
              promote_upstream_mesh: true,
              fields: { slicer: "auto", action: "open_in_slicer", material: "PETG" },
              input_mappings: [{ source: "prev.outputs.batch_summary", target_field: "notes", mode: "field" }],
            },
          ],
        };
      } else if (kind === "dfm-cnc-quote") {
        activePipelineDraft = {
          id: "",
          name: "CNC DFM → Stock & 2D DXF Prep → CNC Cost Quote",
          description: "Audit 3-axis CNC undercuts, generate billet stock + 2D DXF/SVG blueprint, and calculate CNC machining quote",
          trigger: { type: "manual" },
          steps: [
            {
              ...makeBlankStep(0, "dfm-inspector"),
              step_id: "step_1",
              trigger_on: "pipeline_start",
              include_session_stl: true,
              forward_upstream_artifacts: false,
              promote_upstream_mesh: false,
              fields: { process: "3-Axis CNC Milling", overhang_limit_deg: 45, min_wall_mm: 1.0, require_signoff_on_warn: false },
              input_mappings: [],
            },
            {
              ...makeBlankStep(1, "cnc-cam-prep"),
              step_id: "step_2",
              trigger_on: "prev_artifact_ready",
              include_session_stl: false,
              forward_upstream_artifacts: true,
              promote_upstream_mesh: true,
              fields: { stock_material: "6061-T6 Aluminum", xy_allowance_mm: 3, z_facing_mm: 1.5, slice_height_pct: 50 },
              input_mappings: [{ source: "prev.outputs.summary_text", target_field: "notes", mode: "field" }],
            },
            {
              ...makeBlankStep(2, "cost-estimator"),
              step_id: "step_3",
              trigger_on: "prev_artifact_ready",
              include_session_stl: false,
              forward_upstream_artifacts: true,
              promote_upstream_mesh: true,
              fields: { process: "3-Axis CNC Milling", material: "6061-T6 Aluminum (CNC)", batch_qty: 10, machine_rate_usd_hr: 75, target_margin_pct: 55 },
              input_mappings: [{ source: "prev.outputs.cam_summary", target_field: "notes", mode: "field" }],
            },
          ],
        };
      } else if (kind === "webhook-to-bambu") {
        activePipelineDraft = {
          id: "",
          name: "Webhook Prep → Bambu Slicer",
          description: "Enrich scan report & forward promoted mesh into Bambu Studio / Slicer",
          trigger: { type: "manual" },
          steps: [
            {
              ...makeBlankStep(0, "webhook-example"),
              step_id: "step_1",
              trigger_on: "pipeline_start",
              include_session_stl: true,
              forward_upstream_artifacts: false,
              promote_upstream_mesh: false,
              fields: { material: "PETG", tag: "qa-verified", include_upstream_summary: true },
              input_mappings: [],
            },
            {
              ...makeBlankStep(1, "bambu-studio"),
              step_id: "step_2",
              trigger_on: "prev_artifact_ready",
              include_session_stl: false,
              forward_upstream_artifacts: true,
              promote_upstream_mesh: true,
              fields: { slicer: "auto", action: "open_in_slicer", material: "PETG" },
              input_mappings: [{ source: "prev.outputs.summary_text", target_field: "notes", mode: "field" }],
            },
          ],
        };
      } else {
        activePipelineDraft = {
          id: "",
          name: "Bambu Slicer → Webhook Log",
          description: "Stage mesh in Bambu Studio / Slicer, then log staged outputs via Webhook",
          trigger: { type: "manual" },
          steps: [
            {
              ...makeBlankStep(0, "bambu-studio"),
              step_id: "step_1",
              trigger_on: "pipeline_start",
              include_session_stl: true,
              forward_upstream_artifacts: false,
              promote_upstream_mesh: false,
              fields: { slicer: "auto", action: "open_in_slicer", material: "PETG" },
              input_mappings: [],
            },
            {
              ...makeBlankStep(1, "webhook-example"),
              step_id: "step_2",
              trigger_on: "prev_completed",
              include_session_stl: false,
              forward_upstream_artifacts: true,
              promote_upstream_mesh: true,
              fields: { material: "PETG", tag: "bambu-staged", include_upstream_summary: true },
              input_mappings: [{ source: "prev.outputs.staged_model", target_field: "note", mode: "field" }],
            },
          ],
        };
      }
      activePipeStepIdx = 0;
      closePipeTemplatesPopover();
      markPipelineDraftDirty(true);
      renderPipelineEditor();
      showToast("Template Loaded", `${activePipelineDraft.name} ready — click Save Pipeline or Run Once.`, "ok");
    }

    function renderPipelineSelector() {
      const sel = document.getElementById("pipeSelect");
      if (!sel) return;
      const curId = activePipelineDraft?.id || "";
      sel.innerHTML = "";
      const draftOpt = document.createElement("option");
      draftOpt.value = "";
      draftOpt.textContent = curId ? "+ Unsaved New Draft…" : (activePipelineDraft?.name ? `Draft: ${activePipelineDraft.name}` : "New Draft Pipeline");
      sel.appendChild(draftOpt);
      pipelinesList.forEach(pl => {
        const opt = document.createElement("option");
        opt.value = pl.id;
        opt.textContent = `${pl.name} (${(pl.steps || []).length} step${(pl.steps || []).length === 1 ? "" : "s"})`;
        sel.appendChild(opt);
      });
      sel.value = curId && pipelinesList.some(p => p.id === curId) ? curId : "";
    }

    function buildMappingRowElement(step, idx, mapIdx, mapping) {
      const prevStep = idx > 0 ? activePipelineDraft.steps[idx - 1] : null;
      const prevExt = prevStep ? getExtensionMeta(prevStep.extension_id) : null;
      const curExt = getExtensionMeta(step.extension_id);

      const row = document.createElement("div");
      row.className = "pipe-mapping-row";

      const srcSel = document.createElement("select");
      srcSel.setAttribute("aria-label", `Step ${idx + 1} mapping source`);
      const srcChoices = [];
      if (prevExt && Array.isArray(prevExt.outputs)) {
        prevExt.outputs.forEach(o => {
          srcChoices.push({ value: `prev.outputs.${o.name}`, label: `prev.outputs.${o.name}` });
        });
      }
      srcChoices.push(
        { value: "prev.message", label: "prev.message" },
        { value: "prev.job_id", label: "prev.job_id" },
        { value: "prev.artifacts.0.name", label: "prev.artifacts.0.name (Artifact)" },
        { value: "session.name", label: "session.name" }
      );
      if (mapping.source && !srcChoices.some(c => c.value === mapping.source)) {
        srcChoices.unshift({ value: mapping.source, label: mapping.source });
      }
      srcChoices.forEach(c => {
        const opt = document.createElement("option");
        opt.value = c.value;
        opt.textContent = c.label;
        srcSel.appendChild(opt);
      });
      srcSel.value = mapping.source || srcChoices[0]?.value || "prev.message";

      const arrow = document.createElement("span");
      arrow.textContent = "→";
      arrow.style.cssText = "color:var(--cyan);font-weight:800;text-align:center;";

      const tgtSel = document.createElement("select");
      tgtSel.setAttribute("aria-label", `Step ${idx + 1} target field`);
      const tgtChoices = [];
      if (curExt && Array.isArray(curExt.fields)) {
        curExt.fields.forEach(f => tgtChoices.push({ value: f.name, label: `${f.label || f.name} (${f.name})` }));
      }
      if (!tgtChoices.length) {
        tgtChoices.push({ value: "note", label: "note" }, { value: "notes", label: "notes" });
      }
      if (mapping.target_field && !tgtChoices.some(c => c.value === mapping.target_field)) {
        tgtChoices.unshift({ value: mapping.target_field, label: mapping.target_field });
      }
      tgtChoices.forEach(c => {
        const opt = document.createElement("option");
        opt.value = c.value;
        opt.textContent = c.label;
        tgtSel.appendChild(opt);
      });
      tgtSel.value = mapping.target_field || tgtChoices[0]?.value || "note";

      const modeSel = document.createElement("select");
      modeSel.setAttribute("aria-label", `Step ${idx + 1} mapping mode`);
      modeSel.innerHTML = `<option value="field">Field</option><option value="artifact">Artifact</option>`;
      modeSel.value = mapping.mode === "artifact" ? "artifact" : "field";

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "sm danger";
      delBtn.textContent = "×";
      delBtn.title = "Remove mapping";

      srcSel.addEventListener("change", () => {
        mapping.source = srcSel.value;
        if (srcSel.value.startsWith("prev.artifacts.") && modeSel.value !== "artifact") {
          modeSel.value = "artifact";
          mapping.mode = "artifact";
        }
        markPipelineDraftDirty(true);
      });
      tgtSel.addEventListener("change", () => { mapping.target_field = tgtSel.value; markPipelineDraftDirty(true); });
      modeSel.addEventListener("change", () => { mapping.mode = modeSel.value; markPipelineDraftDirty(true); });
      delBtn.addEventListener("click", () => {
        step.input_mappings.splice(mapIdx, 1);
        markPipelineDraftDirty(true);
        renderPipelineSteps();
      });

      row.appendChild(srcSel);
      row.appendChild(arrow);
      row.appendChild(tgtSel);
      row.appendChild(modeSel);
      row.appendChild(delBtn);
      return row;
    }

    function renderPipelineSteps() {
      if (!activePipelineDraft) activePipelineDraft = makeBlankPipeline();
      const listEl = document.getElementById("pipeStepsList");
      if (!listEl) return;
      destroyOverridePickers(activePipeOverridePickers);
      listEl.innerHTML = "";

      const steps = activePipelineDraft.steps || [];
      if (activePipeStepIdx >= steps.length) activePipeStepIdx = Math.max(0, steps.length - 1);

      const flowEl = document.getElementById("pipeFlowPreview");
      if (flowEl) {
        flowEl.replaceChildren();
        if (!steps.length) {
          const emptyHint = document.createElement("span");
          emptyHint.style.color = "var(--muted)";
          emptyHint.textContent = "No pipeline steps yet — pick a template or click + Add Step.";
          flowEl.appendChild(emptyHint);
        } else {
          const startChip = document.createElement("span");
          startChip.className = "pipe-flow-node";
          startChip.style.cssText = "border-color:rgba(16,185,129,0.45);background:rgba(16,185,129,0.12);";
          startChip.textContent = "📦 Finished CAD / Scan";
          flowEl.appendChild(startChip);

          steps.forEach((st, i) => {
            const arrow = document.createElement("span");
            arrow.className = "pipe-flow-arrow";
            arrow.textContent = "→";
            flowEl.appendChild(arrow);

            const em = getExtensionMeta(st.extension_id);
            const lbl = em?.name || st.extension_id || `Step ${i + 1}`;
            const nodeBtn = document.createElement("button");
            nodeBtn.type = "button";
            nodeBtn.className = `pipe-flow-node${i === activePipeStepIdx ? " is-active" : ""}`;
            nodeBtn.dataset.flowStepIndex = String(i);
            nodeBtn.setAttribute("data-testid", `pipe-flow-node-${i}`);
            const dot = document.createElement("span");
            dot.className = `studio-dot ${em?.connected ? "ok" : "off"}`;
            nodeBtn.appendChild(dot);
            nodeBtn.appendChild(document.createTextNode(`${i + 1}. ${lbl}`));
            nodeBtn.addEventListener("click", () => {
              activePipeStepIdx = i;
              renderPipelineSteps();
              const targetCard = listEl.querySelector(`.pipe-step-card[data-step-index="${i}"]`);
              targetCard?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
            });
            flowEl.appendChild(nodeBtn);
          });
        }
      }
      steps.forEach((step, idx) => {
        step.step_id = step.step_id || `step_${idx + 1}`;
        const ext = getExtensionMeta(step.extension_id);
        const isExpanded = idx === activePipeStepIdx;
        const card = document.createElement("div");
        card.className = `pipe-step-card${isExpanded ? " is-active" : " is-collapsed"}`;
        card.dataset.stepIndex = String(idx);
        card.setAttribute("data-testid", `pipe-step-card-${idx}`);

        // Accordion Header
        const head = document.createElement("div");
        head.className = "pipe-step-head";
        head.setAttribute("role", "button");
        head.setAttribute("tabindex", "0");
        head.setAttribute("aria-expanded", String(isExpanded));

        const titleWrap = document.createElement("div");
        titleWrap.className = "row-auto";
        titleWrap.style.cssText = "gap:8px;min-width:0;flex:1 1 240px;";
        const chevSpan = document.createElement("span");
        chevSpan.style.cssText = "color:var(--cyan);font-size:11px;width:12px;text-align:center;";
        chevSpan.textContent = isExpanded ? "▾" : "▸";
        const stepBadge = document.createElement("span");
        stepBadge.className = "badge b-a";
        stepBadge.textContent = `Step ${idx + 1}`;
        const stepName = document.createElement("strong");
        stepName.textContent = `${ext?.icon || "🔌"} ${ext?.name || step.extension_id}`;
        titleWrap.appendChild(chevSpan);
        titleWrap.appendChild(stepBadge);
        titleWrap.appendChild(stepName);
        if (!isExpanded) {
          const sumSpan = document.createElement("span");
          sumSpan.className = "pipe-step-summary";
          sumSpan.textContent = summarizePipelineStep(step, idx);
          titleWrap.appendChild(sumSpan);
        }

        const toggleAccordion = () => {
          activePipeStepIdx = isExpanded ? -1 : idx;
          renderPipelineSteps();
        };
        head.addEventListener("click", (ev) => {
          if (ev.target.closest("button")) return;
          toggleAccordion();
        });
        head.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            toggleAccordion();
          }
        });

        const btns = document.createElement("div");
        btns.className = "row-auto";
        btns.style.gap = "6px";

        const upBtn = document.createElement("button");
        upBtn.type = "button";
        upBtn.className = "sm ghost";
        upBtn.textContent = "↑";
        upBtn.disabled = idx === 0;
        upBtn.setAttribute("aria-label", `Move step ${idx + 1} up`);
        upBtn.title = "Move step up";
        upBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          if (idx <= 0) return;
          const tmp = steps[idx - 1];
          steps[idx - 1] = steps[idx];
          steps[idx] = tmp;
          if (idx - 1 === 0) steps[0].trigger_on = "pipeline_start";
          activePipeStepIdx = idx - 1;
          markPipelineDraftDirty(true);
          renderPipelineSteps();
        });

        const downBtn = document.createElement("button");
        downBtn.type = "button";
        downBtn.className = "sm ghost";
        downBtn.textContent = "↓";
        downBtn.disabled = idx >= steps.length - 1;
        downBtn.setAttribute("aria-label", `Move step ${idx + 1} down`);
        downBtn.title = "Move step down";
        downBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          if (idx >= steps.length - 1) return;
          const tmp = steps[idx + 1];
          steps[idx + 1] = steps[idx];
          steps[idx] = tmp;
          if (idx === 0) steps[0].trigger_on = "pipeline_start";
          activePipeStepIdx = idx + 1;
          markPipelineDraftDirty(true);
          renderPipelineSteps();
        });

        const rmBtn = document.createElement("button");
        rmBtn.type = "button";
        rmBtn.className = "sm danger";
        rmBtn.textContent = "Remove";
        rmBtn.disabled = steps.length <= 1;
        rmBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          if (steps.length <= 1) return;
          steps.splice(idx, 1);
          if (steps[0]) steps[0].trigger_on = "pipeline_start";
          activePipeStepIdx = Math.min(activePipeStepIdx, steps.length - 1);
          markPipelineDraftDirty(true);
          renderPipelineSteps();
        });

        btns.appendChild(upBtn);
        btns.appendChild(downBtn);
        btns.appendChild(rmBtn);
        head.appendChild(titleWrap);
        head.appendChild(btns);
        card.appendChild(head);

        const bodyWrap = document.createElement("div");
        bodyWrap.className = "pipe-step-body";

        // Extension picker + Trigger picker
        const topGrid = document.createElement("div");
        topGrid.className = "field-grid-2";

        const extField = document.createElement("div");
        extField.className = "field";
        const extLbl = document.createElement("label");
        extLbl.textContent = "Extension";
        const extSel = document.createElement("select");
        extSel.setAttribute("aria-label", `Step ${idx + 1} Extension`);
        const extOptions = [...extensionsList];
        if (step.extension_id && !extOptions.some(e => e.id === step.extension_id)) {
          extOptions.unshift({ id: step.extension_id, name: `${step.extension_id} (offline)`, connected: false });
        }
        extOptions.forEach(e => {
          const opt = document.createElement("option");
          opt.value = e.id;
          opt.textContent = `${e.icon || "🔌"} ${e.name || e.id}${e.connected ? "" : " (Offline)"}`;
          extSel.appendChild(opt);
        });
        extSel.value = step.extension_id;
        extSel.addEventListener("change", () => {
          step.extension_id = extSel.value;
          const nextExt = getExtensionMeta(step.extension_id);
          const nextFields = {};
          if (nextExt && Array.isArray(nextExt.fields)) {
            nextExt.fields.forEach(f => {
              if (f.default !== undefined) nextFields[f.name] = f.default;
            });
          }
          step.fields = nextFields;
          markPipelineDraftDirty(true);
          renderPipelineSteps();
        });
        extField.appendChild(extLbl);
        extField.appendChild(extSel);

        const trigField = document.createElement("div");
        trigField.className = "field";
        const trigLbl = document.createElement("label");
        trigLbl.textContent = "Trigger";
        const trigSel = document.createElement("select");
        trigSel.setAttribute("aria-label", `Step ${idx + 1} Trigger`);
        const trigOpts = idx === 0
          ? [{ value: "pipeline_start", label: "Start (Pipeline Start)" }]
          : [
              { value: "prev_completed", label: "When Previous Completes" },
              { value: "prev_artifact_ready", label: "When Previous Produces Artifact" },
              { value: "prev_any_finished", label: "When Previous Finishes (Any)" },
              { value: "pipeline_start", label: "Start" },
            ];
        trigOpts.forEach(o => {
          const opt = document.createElement("option");
          opt.value = o.value;
          opt.textContent = o.label;
          trigSel.appendChild(opt);
        });
        if (idx === 0) step.trigger_on = "pipeline_start";
        trigSel.value = step.trigger_on || (idx === 0 ? "pipeline_start" : "prev_completed");
        trigSel.addEventListener("change", () => { step.trigger_on = trigSel.value; markPipelineDraftDirty(true); });
        trigField.appendChild(trigLbl);
        trigField.appendChild(trigSel);

        topGrid.appendChild(extField);
        topGrid.appendChild(trigField);
        bodyWrap.appendChild(topGrid);

        // Pass previous artifact/mesh + Include session STL toggles
        const toggleGrid = document.createElement("div");
        toggleGrid.className = "row-auto";
        toggleGrid.style.gap = "10px";

        const stlLabel = document.createElement("label");
        stlLabel.className = "check-pill";
        stlLabel.style.cssText = "padding:7px 11px;font-size:12px;";
        const stlChk = document.createElement("input");
        stlChk.type = "checkbox";
        stlChk.checked = Boolean(step.include_session_stl);
        stlChk.addEventListener("change", () => { step.include_session_stl = stlChk.checked; markPipelineDraftDirty(true); });
        stlLabel.appendChild(stlChk);
        stlLabel.appendChild(document.createTextNode("Include project STL"));
        toggleGrid.appendChild(stlLabel);

        if (idx > 0) {
          const upLabel = document.createElement("label");
          upLabel.className = "check-pill";
          upLabel.style.cssText = "padding:7px 11px;font-size:12px;";
          const upChk = document.createElement("input");
          upChk.type = "checkbox";
          upChk.checked = Boolean(step.forward_upstream_artifacts || step.promote_upstream_mesh);
          upChk.addEventListener("change", () => {
            step.forward_upstream_artifacts = upChk.checked;
            step.promote_upstream_mesh = upChk.checked;
            markPipelineDraftDirty(true);
          });
          upLabel.appendChild(upChk);
          upLabel.appendChild(document.createTextNode("Pass previous artifact/mesh"));
          toggleGrid.appendChild(upLabel);
        }
        bodyWrap.appendChild(toggleGrid);

        // Simple "Map previous output -> field" section for steps >= 2
        if (idx > 0) {
          const mapWrap = document.createElement("div");
          mapWrap.style.cssText = "display:flex;flex-direction:column;gap:7px;padding:10px 12px;border-radius:10px;background:rgba(15,23,42,0.55);border:1px solid var(--border);";
          const mapHead = document.createElement("div");
          mapHead.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:8px;";
          mapHead.innerHTML = `<span style="font-size:11.5px;font-weight:700;color:var(--muted);">Map previous output → field</span>`;
          const addMapBtn = document.createElement("button");
          addMapBtn.type = "button";
          addMapBtn.className = "sm ghost";
          addMapBtn.textContent = "+ Map Output";
          addMapBtn.addEventListener("click", () => {
            if (!Array.isArray(step.input_mappings)) step.input_mappings = [];
            const prevExt = getExtensionMeta(steps[idx - 1].extension_id);
            const firstOut = prevExt?.outputs?.[0]?.name;
            const defaultSrc = firstOut ? `prev.outputs.${firstOut}` : "prev.message";
            const defaultTgt = ext?.fields?.find(f => f.type === "textarea" || f.type === "text")?.name || ext?.fields?.[0]?.name || "note";
            step.input_mappings.push({ source: defaultSrc, target_field: defaultTgt, mode: "field" });
            markPipelineDraftDirty(true);
            renderPipelineSteps();
          });
          mapHead.appendChild(addMapBtn);
          mapWrap.appendChild(mapHead);

          const mappings = Array.isArray(step.input_mappings) ? step.input_mappings : [];
          if (!mappings.length) {
            const hint = document.createElement("div");
            hint.style.cssText = "font-size:11px;color:var(--muted);";
            hint.textContent = "Optional: route an upstream output or artifact into a field below.";
            mapWrap.appendChild(hint);
          } else {
            mappings.forEach((mp, mapIdx) => {
              mapWrap.appendChild(buildMappingRowElement(step, idx, mapIdx, mp));
            });
          }
          bodyWrap.appendChild(mapWrap);
        }

        // Inline extension fields
        const extFields = Array.isArray(ext?.fields) ? ext.fields : [];
        if (extFields.length) {
          const fieldsGrid = document.createElement("div");
          fieldsGrid.className = "field-grid-2";
          if (!step.fields || typeof step.fields !== "object") step.fields = {};

          const stepProcLow = String(step.fields.process || "").trim().toLowerCase();
          const isNonFdmStepProcess = Boolean(stepProcLow) && !stepProcLow.includes("fdm");
          const stepAgentMode = String(step.fields.agent_mode || "inherit_studio");
          let stepAiProviderCtrl = null;
          let stepAiModelMountSpec = null;
          let addedStepInheritedRow = false;

          const maybeInsertStepInheritedRow = () => {
            if (addedStepInheritedRow) return;
            addedStepInheritedRow = true;
            fieldsGrid.appendChild(buildInheritedFilamentRow("pipe-inherited-filament"));
          };

          extFields.forEach((f, fIdx) => {
            const fname = String(f.name || `field_${fIdx}`);
            if (isNonFdmStepProcess && ["infill_pct", "wall_loops", "printer_bed"].includes(fname)) return;
            if ((fname === "ai_provider" || fname === "ai_model") && stepAgentMode !== "custom_override") return;
            if (isInheritedFilamentField(step.extension_id, f, step.fields)) {
              if (fname === "material") delete step.fields.material;
              if (fname === "filament_slot" && step.fields.filament_slot !== "auto_match") {
                delete step.fields.filament_slot;
              }
              maybeInsertStepInheritedRow();
              return;
            }
            const ftype = String(f.type || "text").toLowerCase();
            const fWrap = document.createElement("div");
            fWrap.className = "field";
            if (ftype === "textarea") fWrap.style.gridColumn = "1 / -1";
            const curVal = step.fields[fname] !== undefined ? step.fields[fname] : f.default;
            const fieldDomId = `pipeStep_${idx}_${fname.replace(/[^A-Za-z0-9_-]/g, "_")}`;

            if (ftype === "checkbox") {
              const lbl = document.createElement("label");
              lbl.className = "check-pill";
              const inp = document.createElement("input");
              inp.type = "checkbox";
              inp.id = fieldDomId;
              inp.checked = Boolean(curVal);
              step.fields[fname] = inp.checked;
              inp.addEventListener("change", () => { step.fields[fname] = inp.checked; markPipelineDraftDirty(true); });
              lbl.appendChild(inp);
              lbl.appendChild(document.createTextNode(f.label || fname));
              fWrap.appendChild(lbl);
            } else {
              const lbl = document.createElement("label");
              lbl.htmlFor = fieldDomId;
              const lblSpan = document.createElement("span");
              lblSpan.textContent = `${f.label || fname}${f.required ? " *" : ""}`;
              lbl.appendChild(lblSpan);
              fWrap.appendChild(lbl);
              let ctrl;
              if (fname === "ai_provider" && ftype === "select") {
                ctrl = document.createElement("select");
                const opts = buildOverrideProviderOptions(f.options, extensionsStudioAgent, cadAgentStatus?.providers);
                const curStr = curVal != null ? String(curVal) : "";
                if (curStr && !opts.some(o => o.value === curStr)) {
                  opts.push({ value: curStr, label: curStr });
                }
                opts.forEach(optMeta => {
                  const opt = document.createElement("option");
                  opt.value = optMeta.value;
                  opt.textContent = optMeta.label;
                  ctrl.appendChild(opt);
                });
                ctrl.value = curStr;
                step.fields[fname] = ctrl.value;
                stepAiProviderCtrl = ctrl;
              } else if (ftype === "select" && Array.isArray(f.options)) {
                ctrl = document.createElement("select");
                f.options.forEach(ov => {
                  const opt = document.createElement("option");
                  if (ov && typeof ov === "object") {
                    opt.value = String(ov.value ?? "");
                    opt.textContent = String(ov.label ?? ov.value ?? "");
                  } else {
                    opt.value = String(ov);
                    opt.textContent = String(ov);
                  }
                  ctrl.appendChild(opt);
                });
                ctrl.value = curVal != null ? String(curVal) : (ctrl.options[0]?.value || "");
                step.fields[fname] = ctrl.value;
                ctrl.addEventListener("change", () => {
                  step.fields[fname] = ctrl.value;
                  markPipelineDraftDirty(true);
                  if (fname === "process" || fname === "agent_mode") renderPipelineSteps();
                });
              } else if (ftype === "textarea") {
                ctrl = document.createElement("textarea");
                ctrl.rows = 2;
                ctrl.placeholder = f.placeholder || "";
                ctrl.value = curVal != null ? String(curVal) : "";
                ctrl.addEventListener("input", () => { step.fields[fname] = ctrl.value; markPipelineDraftDirty(true); });
              } else {
                ctrl = document.createElement("input");
                ctrl.type = ftype === "number" ? "number" : "text";
                if (ftype === "number") ctrl.step = "any";
                ctrl.placeholder = f.placeholder || "";
                ctrl.value = curVal != null ? String(curVal) : "";
                if (fname !== "ai_model") {
                  ctrl.addEventListener("input", () => {
                    step.fields[fname] = ftype === "number" ? (ctrl.value === "" ? null : Number(ctrl.value)) : ctrl.value;
                    markPipelineDraftDirty(true);
                  });
                }
              }
              ctrl.id = fieldDomId;
              ctrl.setAttribute("aria-label", `${f.label || fname} (Step ${idx + 1})`);
              if (fname === "ai_model") {
                stepAiModelMountSpec = { fWrap, lbl, ctrl };
              } else {
                fWrap.appendChild(ctrl);
              }
              if (fname === "agent_mode") {
                const hint = document.createElement("div");
                hint.style.cssText = "font-size:11px;color:var(--muted);margin-top:3px;";
                hint.textContent = formatStudioAgentHint();
                fWrap.appendChild(hint);
              }
            }
            fieldsGrid.appendChild(fWrap);
          });

          if (stepAiModelMountSpec) {
            const stepPicker = mountAgentOverrideModelPicker({
              doc: document,
              win: window,
              wrapEl: stepAiModelMountSpec.fWrap,
              labelEl: stepAiModelMountSpec.lbl,
              inputEl: stepAiModelMountSpec.ctrl,
              getProviderId: () => resolveEffectiveOverrideProvider(stepAiProviderCtrl?.value || step.fields.ai_provider || "", extensionsStudioAgent, cadAgentStatus?.config),
              getChoices: (provId) => modelChoicesFor(provId),
              getRecentModels: (provId) => recentModelsFor(provId),
              getDefaultModel: (provId) => defaultModelFor(provId),
              getStatusText: (provId) => describeModelDiscovery(provId, modelEntryFor(provId), ""),
              supportsDiscovery: (provId) => providerSupportsDiscovery(provId),
              needsKey: (provId) => providerNeedsKey(provId, ""),
              fetchModels: (provId, opts) => fetchProviderModels(provId, opts),
              formatLabel: (id, label) => formatModelLabel(id, label),
              onValueChange: (val) => {
                step.fields.ai_model = val;
                markPipelineDraftDirty(true);
              },
            });
            activePipeOverridePickers.push(stepPicker);
            stepAiProviderCtrl?.addEventListener("change", () => {
              step.fields.ai_provider = stepAiProviderCtrl.value;
              markPipelineDraftDirty(true);
              stepPicker.syncForProvider({ clearStaleModel: true });
            });
            stepPicker.syncForProvider({ clearStaleModel: false });
          } else if (stepAiProviderCtrl) {
            stepAiProviderCtrl.addEventListener("change", () => {
              step.fields.ai_provider = stepAiProviderCtrl.value;
              markPipelineDraftDirty(true);
            });
          }

          bodyWrap.appendChild(fieldsGrid);
        }

        // Per-step Advanced disclosure: Artifact Filter & Timeout (s)
        const advDetails = document.createElement("details");
        advDetails.className = "pipe-step-advanced";
        advDetails.setAttribute("data-testid", `pipe-step-advanced-${idx}`);
        const advSummary = document.createElement("summary");
        const afList = normalizeArtifactFilterInput(step.artifact_filter);
        const effTimeout = normalizeStepTimeoutS(step.timeout_s);
        advSummary.textContent = `Advanced · Artifact Filter (${afList.length ? afList.join(", ") : "any"}) · Timeout ${effTimeout}s`;
        advDetails.appendChild(advSummary);

        const advGrid = document.createElement("div");
        advGrid.className = "field-grid-2";
        advGrid.style.marginTop = "8px";

        const afField = document.createElement("div");
        afField.className = "field";
        const afLbl = document.createElement("label");
        afLbl.htmlFor = `pipeStep_${idx}_artifact_filter`;
        afLbl.textContent = "Artifact Filter (extensions)";
        const afInp = document.createElement("input");
        afInp.type = "text";
        afInp.id = `pipeStep_${idx}_artifact_filter`;
        afInp.setAttribute("data-testid", `pipe-step-artifact-filter-${idx}`);
        afInp.placeholder = "e.g. .3mf, .stl (blank = all)";
        afInp.value = afList.join(", ");
        afInp.addEventListener("input", () => {
          step.artifact_filter = normalizeArtifactFilterInput(afInp.value);
          advSummary.textContent = `Advanced · Artifact Filter (${step.artifact_filter.length ? step.artifact_filter.join(", ") : "any"}) · Timeout ${normalizeStepTimeoutS(step.timeout_s)}s`;
          markPipelineDraftDirty(true);
        });
        afField.appendChild(afLbl);
        afField.appendChild(afInp);

        const toField = document.createElement("div");
        toField.className = "field";
        const toLbl = document.createElement("label");
        toLbl.htmlFor = `pipeStep_${idx}_timeout_s`;
        toLbl.textContent = "Timeout (seconds, 5–600)";
        const toInp = document.createElement("input");
        toInp.type = "number";
        toInp.min = "5";
        toInp.max = "600";
        toInp.step = "5";
        toInp.id = `pipeStep_${idx}_timeout_s`;
        toInp.setAttribute("data-testid", `pipe-step-timeout-${idx}`);
        toInp.value = String(effTimeout);
        toInp.addEventListener("input", () => {
          step.timeout_s = normalizeStepTimeoutS(toInp.value);
          const curAf = normalizeArtifactFilterInput(step.artifact_filter);
          advSummary.textContent = `Advanced · Artifact Filter (${curAf.length ? curAf.join(", ") : "any"}) · Timeout ${step.timeout_s}s`;
          markPipelineDraftDirty(true);
        });
        toField.appendChild(toLbl);
        toField.appendChild(toInp);

        advGrid.appendChild(afField);
        advGrid.appendChild(toField);
        advDetails.appendChild(advGrid);
        bodyWrap.appendChild(advDetails);

        card.appendChild(bodyWrap);
        listEl.appendChild(card);
      });
    }

    function renderPipelineEditor() {
      if (!activePipelineDraft) activePipelineDraft = makeBlankPipeline();
      const nameEl = document.getElementById("pipeNameInput");
      const trigEl = document.getElementById("pipeTriggerSelect");
      if (nameEl && document.activeElement !== nameEl) nameEl.value = activePipelineDraft.name || "";
      if (trigEl) trigEl.value = activePipelineDraft.trigger?.type || "manual";
      resetPipeDeleteConfirm();
      syncPipelineDirtyUI();
      renderPipelineSelector();
      renderPipelineSteps();
    }

    document.getElementById("pipeNameInput")?.addEventListener("input", (e) => {
      if (!activePipelineDraft) activePipelineDraft = makeBlankPipeline();
      activePipelineDraft.name = e.target.value;
      markPipelineDraftDirty(true);
    });
    document.getElementById("pipeTriggerSelect")?.addEventListener("change", (e) => {
      if (!activePipelineDraft) activePipelineDraft = makeBlankPipeline();
      activePipelineDraft.trigger = { ...(activePipelineDraft.trigger || {}), type: e.target.value || "manual" };
      markPipelineDraftDirty(true);
    });

    function navigateToPipelineProgress(run, { eventKind = "started", notify = true } = {}) {
      if (!run?.run_id) return;
      const idx = pipelineRunsList.findIndex(r => r.run_id === run.run_id);
      if (idx >= 0) pipelineRunsList[idx] = run;
      else pipelineRunsList.unshift(run);
      activePipelineRunId = run.run_id;

      if (studioShellRef) {
        studioShellRef.setStage(4);
        studioShellRef.setStage4Mode?.("pipelines");
        studioShellRef.expandCard?.("s4-pipelines");
      } else {
        switchTab("extensions");
      }
      renderPipelineRunsDropdown();
      renderPipelineRun(run);
      requestAnimationFrame(() => {
        document.getElementById("pipeRunCard")?.scrollIntoView({ behavior: "smooth", block: "start" });
      });
      if (run.status === "running" || run.status === "queued") {
        pollPipelineRun(run.run_id);
      }

      if (notify) {
        const pName = run.pipeline_name || run.pipeline_id || "Pipeline";
        const trigTxt = formatTriggerLabel(run.trigger_event);
        const chain = (run.step_results || []).map(s => s.extension_id || s.step_id).filter(Boolean).join(" → ");
        if (eventKind === "waiting_input") {
          const nKey = `${run.run_id}:waiting:${run.paused_step_index ?? 0}`;
          if (!notifiedPipelineStatusKeys.has(nKey)) {
            notifiedPipelineStatusKeys.add(nKey);
            const title = `Pipeline Needs Input: ${pName}`;
            const body = `${trigTxt} · Step ${(run.paused_step_index ?? 0) + 1} is waiting for your decision.`;
            showToast(title, body, "warn", 9000);
            if (typeof document !== "undefined" && document.hidden) {
              fireBrowserReconNotification("need_help", `OrbitScan: ${title}`, body);
            }
          }
        } else {
          const nKey = `${run.run_id}:started`;
          if (!notifiedPipelineStatusKeys.has(nKey)) {
            notifiedPipelineStatusKeys.add(nKey);
            const title = `Pipeline Started: ${pName}`;
            const body = `${trigTxt}${chain ? ` · ${chain}` : ""}`;
            showToast(title, body, "info", 7000);
            if (typeof document !== "undefined" && document.hidden) {
              fireBrowserReconNotification("queue_started", `OrbitScan: ${title}`, body);
            }
          }
        }
      }
    }

    function renderPipelineRun(run) {
      const card = document.getElementById("pipeRunCard");
      const badge = document.getElementById("pipeRunStatusBadge");
      const progressEl = document.getElementById("pipeRunProgress");
      const metaEl = document.getElementById("pipeRunMeta");
      const resumeBox = document.getElementById("pipeResumeBox");
      const resumePrompt = document.getElementById("pipeResumePrompt");
      const stepsEl = document.getElementById("pipeRunStepsList");
      if (!card || !run) return;

      card.style.display = "flex";
      activePipelineRunId = run.run_id;
      lastPipelineRunObj = run;
      agentChatRef?.syncFromPipelineRun?.(run);
      syncStudioShellState();
      badge.className = "badge " + extStatusBadgeClass(run.status);
      badge.textContent = String(run.status || "running").toUpperCase();
      if (progressEl) renderPipelineProgressSummary(progressEl, run, { doc: document });

      metaEl.innerHTML = `Run <code>${escHtml(run.run_id)}</code> · Pipeline: <b>${escHtml(run.pipeline_name || run.pipeline_id)}</b>${run.error ? ` · <span style="color:#fca5a5;">${escHtml(run.error)}</span>` : ""}`;

      if (run.status === "waiting_input") {
        const pausedStep = (run.step_results || [])[run.paused_step_index ?? 0];
        resumeBox.style.display = "flex";
        const reasons = [];
        if (Array.isArray(pausedStep?.open_questions) && pausedStep.open_questions.length) {
          reasons.push(pausedStep.open_questions.join(" "));
        }
        if (Array.isArray(pausedStep?.failures) && pausedStep.failures.length) {
          reasons.push(`Failures: ${pausedStep.failures.join("; ")}`);
        }
        if (Array.isArray(pausedStep?.warnings) && pausedStep.warnings.length && !reasons.length) {
          reasons.push(`Warnings: ${pausedStep.warnings.join("; ")}`);
        }
        if (pausedStep?.message && !reasons.some(r => r.includes(pausedStep.message))) {
          reasons.push(pausedStep.message);
        }
        resumePrompt.textContent = reasons.length
          ? reasons.join(" — ")
          : `Step ${(run.paused_step_index ?? 0) + 1} (${pausedStep?.extension_id || "extension"}) is paused waiting for your reply.`;
      } else {
        resumeBox.style.display = "none";
      }

      stepsEl.innerHTML = "";
      (run.step_results || []).forEach(sr => {
        const item = document.createElement("div");
        const cls = sr.status === "waiting_input"
          ? "waiting"
          : sr.status === "completed"
            ? "completed"
            : sr.status === "failed"
              ? "failed"
              : (sr.status === "running" || sr.status === "queued")
                ? "running"
                : "";
        item.className = `pipe-run-step ${cls}`;

        const outEntries = Object.entries(sr.outputs || {}).filter(([, v]) => v !== null && v !== undefined && v !== "");
        const outHtml = outEntries.length
          ? `<div style="font-size:11.5px;color:#cbd5e1;display:flex;flex-wrap:wrap;gap:6px;">${outEntries.map(([k, v]) =>
              `<span class="badge b-muted" style="max-width:100%;white-space:normal;">${escHtml(humanizeOutputKey(k))}: ${escHtml(formatOutputValue(v))}</span>`
            ).join("")}</div>`
          : "";

        const arts = Array.isArray(sr.artifacts) ? sr.artifacts : [];

        const sentMeta = sr.inputs_sent || {};
        const sentTags = [];
        if (sentMeta.promoted_mesh_filename) sentTags.push(`Promoted mesh: ${sentMeta.promoted_mesh_filename}`);
        if (Array.isArray(sentMeta.artifacts_in_names) && sentMeta.artifacts_in_names.length) {
          sentTags.push(`Forwarded: ${sentMeta.artifacts_in_names.join(", ")}`);
        }

        const stageHtml = sr.stage ? `<span class="pipe-stage-pill">${escHtml(sr.stage)}</span>` : "";
        const inspectBtnHtml = (sr.job_id && sr.extension_id)
          ? `<button type="button" class="sm ghost pipe-inspect-job-btn" data-testid="pipe-step-inspect-job" data-ext-id="${escHtml(sr.extension_id)}" data-job-id="${escHtml(sr.job_id)}" style="padding:2px 8px;font-size:11px;min-height:24px;">Inspect Job →</button>`
          : "";
        item.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
            <span style="display:inline-flex;align-items:center;gap:7px;flex-wrap:wrap;">
              <span style="font-weight:700;font-size:13px;">Step ${(sr.step_index ?? 0) + 1} · ${escHtml(getExtensionMeta(sr.extension_id)?.name || sr.extension_id)}</span>
              ${stageHtml}
            </span>
            <span class="row-auto" style="gap:6px;">
              ${inspectBtnHtml}
              <span class="badge ${extStatusBadgeClass(sr.status)}">${escHtml(sr.status || "pending")}</span>
            </span>
          </div>
          ${sr.message ? `<div style="font-size:12px;color:var(--muted);">${escHtml(sr.message)}</div>` : ""}
          ${sentTags.length ? `<div style="font-size:11px;color:var(--cyan);">${escHtml(sentTags.join(" · "))}</div>` : ""}
          ${["completed", "waiting_input"].includes(sr.status) ? slicerFileCardHtml(arts, { needsReply: sr.status === "waiting_input" }) : ""}
          ${outHtml}
        `;
        item.querySelector(".pipe-inspect-job-btn")?.addEventListener("click", async (ev) => {
          const eid = ev.currentTarget.dataset.extId;
          const jid = ev.currentTarget.dataset.jobId;
          if (!eid || !jid) return;
          studioShellRef?.setStage4Mode?.("extension");
          await selectExtension(eid, false);
          await selectExtensionJob(eid, jid);
          document.getElementById("extJobsCard")?.scrollIntoView?.({ behavior: "smooth", block: "start" });
        });
        item.querySelector(".slicer-file-card .artifact-dl-btn")?.addEventListener("click", (ev) => {
          ev.preventDefault();
          downloadArtifactFile(ev.currentTarget.dataset.dlUrl, ev.currentTarget.dataset.dlName);
        });
        if (arts.length) {
          const artRow = document.createElement("div");
          artRow.className = "ext-artifacts";
          renderArtifactPreviewLinks(artRow, arts);
          item.appendChild(artRow);
        }
        stepsEl.appendChild(item);
      });
    }

    function renderPipelineRunsDropdown() {
      const sel = document.getElementById("pipeRunSelect");
      if (!sel) return;
      sel.innerHTML = "";
      if (!pipelineRunsList.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "No pipeline runs yet";
        sel.appendChild(opt);
        return;
      }
      pipelineRunsList.forEach(r => {
        const opt = document.createElement("option");
        opt.value = r.run_id;
        opt.textContent = `${r.pipeline_name || r.pipeline_id} · ${r.status} (${r.run_id})`;
        sel.appendChild(opt);
      });
      if (activePipelineRunId && pipelineRunsList.some(r => r.run_id === activePipelineRunId)) {
        sel.value = activePipelineRunId;
      }
    }

    function stopPipelineRunPoll() {
      if (activePipelineRunPoll) {
        clearTimeout(activePipelineRunPoll);
        activePipelineRunPoll = null;
      }
    }

    async function pollPipelineRun(runId) {
      stopPipelineRunPoll();
      if (!runId) return;
      try {
        const res = await projectFetch(`/api/pipelines/runs/${encodeURIComponent(runId)}`);
        if (!res.ok) return;
        const run = await res.json();
        const idx = pipelineRunsList.findIndex(r => r.run_id === run.run_id);
        if (idx >= 0) pipelineRunsList[idx] = run;
        else pipelineRunsList.unshift(run);
        renderPipelineRunsDropdown();
        renderPipelineRun(run);
        if (run.status === "running") {
          activePipelineRunPoll = setTimeout(() => pollPipelineRun(runId), 650);
        }
      } catch (_) {}
    }

    async function fetchPipelines({ forceReplaceDraft = false } = {}) {
      try {
        const res = await projectFetch(`/api/pipelines?session_id=${encodeURIComponent(currentSession?.id || "")}`);
        if (!res.ok) return;
        const data = await res.json();
        pipelinesList = Array.isArray(data.pipelines) ? data.pipelines : [];
        pipelineRunsList = Array.isArray(data.runs) ? data.runs : [];
        if (!activePipelineDraft || (!activePipelineDraft.id && !pipelineDraftDirty && pipelinesList.length > 0)) {
          activePipelineDraft = pipelinesList[0] ? JSON.parse(JSON.stringify(pipelinesList[0])) : makeBlankPipeline();
          pipelineDraftDirty = false;
        } else if (activePipelineDraft.id && (forceReplaceDraft || !pipelineDraftDirty)) {
          const refreshed = pipelinesList.find(p => p.id === activePipelineDraft.id);
          if (refreshed) {
            activePipelineDraft = JSON.parse(JSON.stringify(refreshed));
            pipelineDraftDirty = false;
          }
        }
        renderPipelineEditor();
        renderPipelineRunsDropdown();
        syncStudioShellState();
        const targetRun = (activePipelineRunId && pipelineRunsList.find(r => r.run_id === activePipelineRunId)) || pipelineRunsList[0];
        if (targetRun) {
          renderPipelineRun(targetRun);
          if (targetRun.status === "running") pollPipelineRun(targetRun.run_id);
        } else {
          stopPipelineRunPoll();
          activePipelineRunId = null;
          const runCard = document.getElementById("pipeRunCard");
          if (runCard) runCard.style.display = "none";
        }
      } catch (err) {
        if (err instanceof ProjectChanged) return;
        console.warn("Failed to load pipelines:", err);
      }
    }

    function collectPipelinePayloadFromUI() {
      if (!activePipelineDraft) activePipelineDraft = makeBlankPipeline();
      const name = (document.getElementById("pipeNameInput")?.value || "").trim() || "Custom Extension Pipeline";
      const trigType = document.getElementById("pipeTriggerSelect")?.value || "manual";
      const steps = (activePipelineDraft.steps || []).map((st, idx) => ({
        step_id: st.step_id || `step_${idx + 1}`,
        extension_id: st.extension_id,
        label: st.label || "",
        trigger_on: idx === 0 ? "pipeline_start" : (st.trigger_on || "prev_completed"),
        artifact_filter: normalizeArtifactFilterInput(st.artifact_filter),
        timeout_s: normalizeStepTimeoutS(st.timeout_s),
        include_session_stl: Boolean(st.include_session_stl),
        include_photos: st.include_photos !== false,
        forward_upstream_artifacts: idx > 0 ? Boolean(st.forward_upstream_artifacts) : false,
        promote_upstream_mesh: idx > 0 ? Boolean(st.promote_upstream_mesh) : false,
        fields: st.fields && typeof st.fields === "object" ? st.fields : {},
        input_mappings: idx > 0 && Array.isArray(st.input_mappings) ? st.input_mappings : [],
      }));
      const payload = {
        name,
        description: activePipelineDraft.description || "",
        trigger: { type: trigType },
        steps,
      };
      if (activePipelineDraft.id) payload.id = activePipelineDraft.id;
      return payload;
    }

    async function saveCurrentPipeline() {
      const statusEl = document.getElementById("pipeSaveStatus");
      const payload = collectPipelinePayloadFromUI();
      const res = await fetch("/api/pipelines", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        if (statusEl) statusEl.textContent = `Save failed: ${err.detail || res.statusText}`;
        showToast("Pipeline save failed", err.detail || res.statusText, "error");
        return null;
      }
      const data = await res.json();
      activePipelineDraft = JSON.parse(JSON.stringify(data.pipeline));
      pipelineDraftDirty = false;
      await fetchPipelines({ forceReplaceDraft: true });
      if (statusEl) {
        statusEl.style.color = "var(--muted)";
        statusEl.textContent = `Saved (${activePipelineDraft.id})`;
      }
      showToast("Pipeline saved", activePipelineDraft.name, "ok");
      return activePipelineDraft;
    }

    document.getElementById("pipeSelect")?.addEventListener("change", (e) => {
      const id = e.target.value;
      activePipeStepIdx = 0;
      if (!id) {
        activePipelineDraft = makeBlankPipeline();
      } else {
        const found = pipelinesList.find(p => p.id === id);
        activePipelineDraft = found ? JSON.parse(JSON.stringify(found)) : makeBlankPipeline();
      }
      pipelineDraftDirty = false;
      renderPipelineEditor();
    });
    document.getElementById("btnPipeNew")?.addEventListener("click", () => {
      activePipeStepIdx = 0;
      activePipelineDraft = makeBlankPipeline();
      markPipelineDraftDirty(true);
      renderPipelineEditor();
    });
    document.getElementById("btnPipeTplPrintPrepBambu")?.addEventListener("click", () => applyPipelineTemplate("print-prep-bambu"));
    document.getElementById("btnPipeTplDfmQuoteBambu")?.addEventListener("click", () => applyPipelineTemplate("dfm-quote-bambu"));
    document.getElementById("btnPipeTplDfmBatchBambu")?.addEventListener("click", () => applyPipelineTemplate("dfm-batch-bambu"));
    document.getElementById("btnPipeTplDfmCncQuote")?.addEventListener("click", () => applyPipelineTemplate("dfm-cnc-quote"));
    document.getElementById("btnPipeTplWebhookBambu")?.addEventListener("click", () => applyPipelineTemplate("webhook-to-bambu"));
    document.getElementById("btnPipeTplBambuWebhook")?.addEventListener("click", () => applyPipelineTemplate("bambu-to-webhook"));
    document.getElementById("btnPipeAddStep")?.addEventListener("click", () => {
      if (!activePipelineDraft) activePipelineDraft = makeBlankPipeline();
      const nextIdx = activePipelineDraft.steps.length;
      const defaultExt = nextIdx === 1 && activePipelineDraft.steps[0]?.extension_id === "webhook-example"
        ? "bambu-studio"
        : getDefaultExtensionIdForStep();
      activePipelineDraft.steps.push(makeBlankStep(nextIdx, defaultExt));
      activePipeStepIdx = nextIdx;
      markPipelineDraftDirty(true);
      renderPipelineSteps();
    });
    document.getElementById("btnPipeSave")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Saving…", async () => {
        await saveCurrentPipeline();
      }).then(() => syncPipelineDirtyUI()));
    document.getElementById("btnPipeDeleteCancel")?.addEventListener("click", resetPipeDeleteConfirm);
    document.getElementById("btnPipeDelete")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const cancelBtn = document.getElementById("btnPipeDeleteCancel");
      const targetId = activePipelineDraft?.id || document.getElementById("pipeSelect")?.value || "";
      const targetName = activePipelineDraft?.name || pipelinesList.find(p => p.id === targetId)?.name || targetId;
      const statusEl = document.getElementById("pipeSaveStatus");
      if (!targetId) {
        activePipelineDraft = makeBlankPipeline();
        pipelineDraftDirty = false;
        activePipeStepIdx = 0;
        if (statusEl) statusEl.textContent = "Draft reset.";
        renderPipelineEditor();
        showToast("Draft cleared", "Started a fresh blank pipeline draft.", "info");
        return;
      }
      if (confirmingPipeDeleteId !== targetId) {
        confirmingPipeDeleteId = targetId;
        btn.textContent = "Confirm Delete?";
        if (cancelBtn) cancelBtn.hidden = false;
        return;
      }
      await withButtonBusy(btn, "Deleting…", async () => {
        try {
          const res = await fetch(`/api/pipelines/${encodeURIComponent(targetId)}`, { method: "DELETE" });
          if (!res.ok) {
            const err = await res.json().catch(() => ({ detail: res.statusText }));
            if (statusEl) statusEl.textContent = `Delete failed: ${err.detail || res.statusText}`;
            showToast("Delete failed", err.detail || res.statusText, "error");
            return;
          }
          if (statusEl) statusEl.textContent = `Deleted "${targetName}" ✓`;
          showToast("Pipeline deleted", targetName, "ok");
          activePipelineDraft = null;
          pipelineDraftDirty = false;
          confirmingPipeDeleteId = null;
          await fetchPipelines({ forceReplaceDraft: true });
        } catch (err) {
          const msg = err?.message || "Network error";
          if (statusEl) statusEl.textContent = `Delete failed: ${msg}`;
          showToast("Delete failed", msg, "error");
        }
      });
      renderPipelineEditor();
    });
    document.getElementById("btnCopyRunAllExt")?.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(".venv/bin/python extensions/run_all.py");
        showToast("Copied launch command", "Run in terminal, then click Refresh Extensions.", "ok");
      } catch (_) {
        showToast("Launch command", ".venv/bin/python extensions/run_all.py", "info");
      }
    });
    document.getElementById("btnCopySingleExtCmd")?.addEventListener("click", async () => {
      const cmd = document.getElementById("extOfflineCmdCode")?.textContent || ".venv/bin/python extensions/run_all.py";
      try {
        await navigator.clipboard.writeText(cmd);
        showToast("Copied start command", cmd, "ok");
      } catch (_) {
        showToast("Start command", cmd, "info");
      }
    });
    document.getElementById("btnPipeRun")?.addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Running…", async () => {
      const offlineIds = (activePipelineDraft?.steps || [])
        .map(s => s.extension_id)
        .filter((eid, i, arr) => eid && arr.indexOf(eid) === i)
        .filter(eid => !extensionsList.some(ext => ext.id === eid && ext.connected));
      if (offlineIds.length > 0) {
        showToast(
          "Start offline extensions first",
          `Offline: ${offlineIds.join(", ")}. Run: .venv/bin/python extensions/run_all.py`,
          "warn",
          6500
        );
        return;
      }

      // Separate Save from Run Once: if this is an existing saved pipeline whose step structure matches
      // disk, run directly with one-off `fields_by_step` overrides without mutating the saved pipeline!
      const savedOnDisk = activePipelineDraft?.id
        ? pipelinesList.find(p => p.id === activePipelineDraft.id) || null
        : null;
      const draftSteps = activePipelineDraft?.steps || [];
      const structureMatchesSaved = Boolean(
        savedOnDisk
        && Array.isArray(savedOnDisk.steps)
        && savedOnDisk.steps.length === draftSteps.length
        && savedOnDisk.steps.every((ss, i) => ss.extension_id === draftSteps[i]?.extension_id)
      );

      let targetPipelineId = savedOnDisk?.id || "";
      let targetPipelineName = savedOnDisk?.name || activePipelineDraft?.name || "Pipeline";
      let runBody = { session_id: currentSession?.id || null, wait: false };

      if (structureMatchesSaved && targetPipelineId) {
        const fieldsByStep = {};
        draftSteps.forEach((st, idx) => {
          const stepKey = savedOnDisk.steps[idx]?.step_id || st.step_id || `step_${idx + 1}`;
          if (st.fields && typeof st.fields === "object") {
            fieldsByStep[stepKey] = { ...st.fields };
          }
        });
        if (Object.keys(fieldsByStep).length) runBody.fields_by_step = fieldsByStep;
      } else {
        const saved = await saveCurrentPipeline();
        if (!saved?.id) return;
        targetPipelineId = saved.id;
        targetPipelineName = saved.name;
      }

      const res = await projectFetch(`/api/pipelines/${encodeURIComponent(targetPipelineId)}/run`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(runBody),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        if (!handleCheckpointBlockedResponse(res, err)) {
          showToast("Pipeline run failed", err.detail || res.statusText, "error");
        }
        return;
      }
      const run = await res.json();
      autoNavigatedPipelineRunIds.add(run.run_id);
      notifiedPipelineStatusKeys.add(`${run.run_id}:started`);
      activePipelineRunId = run.run_id;
      pipelineRunsList.unshift(run);
      studioShellRef?.setStage4Mode?.("pipelines");
      studioShellRef?.expandCard?.("s4-pipelines");
      renderPipelineRunsDropdown();
      renderPipelineRun(run);
      document.getElementById("pipeRunCard")?.scrollIntoView({ behavior: "smooth", block: "start" });
      showToast(
        "Pipeline started",
        pipelineDraftDirty && structureMatchesSaved
          ? `${targetPipelineName} — running once with temporary field overrides (saved definition unchanged)`
          : `${targetPipelineName} (${run.run_id})`,
        "ok"
      );
      pollPipelineRun(run.run_id);
    }));
    document.getElementById("pipeRunSelect")?.addEventListener("change", (e) => {
      const rid = e.target.value;
      if (rid) pollPipelineRun(rid);
    });
    document.getElementById("btnRefreshPipeRun")?.addEventListener("click", () => {
      if (activePipelineRunId) pollPipelineRun(activePipelineRunId);
    });
    async function resumePipelineWithPayload(bodyPayload, btnEl, busyLabel) {
      if (!activePipelineRunId) return;
      const doResume = async () => {
        const res = await projectFetch(`/api/pipelines/runs/${encodeURIComponent(activePipelineRunId)}/resume`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ...bodyPayload, wait: false }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Resume failed", err.detail || res.statusText, "error");
          return;
        }
        const inp = document.getElementById("pipeResumeReplyInput");
        if (inp) inp.value = "";
        const run = await res.json();
        renderPipelineRun(run);
        showToast("Pipeline updated", run.run_id, "ok");
        pollPipelineRun(run.run_id);
      };
      if (btnEl) await withButtonBusy(btnEl, busyLabel, doResume);
      else await doResume();
    }
    document.getElementById("btnPipeApproveGate")?.addEventListener("click", (e) => {
      const note = document.getElementById("pipeResumeReplyInput")?.value.trim() || "";
      resumePipelineWithPayload({ decision: "approve", reply_message: note || "approve" }, e.currentTarget, "Approving…");
    });
    document.getElementById("btnPipeRejectGate")?.addEventListener("click", (e) => {
      const note = document.getElementById("pipeResumeReplyInput")?.value.trim() || "";
      resumePipelineWithPayload({ decision: "reject", reply_message: note || "reject" }, e.currentTarget, "Rejecting…");
    });
    document.getElementById("btnPipeResumeRun")?.addEventListener("click", (e) => {
      const reply = document.getElementById("pipeResumeReplyInput")?.value.trim() || "";
      resumePipelineWithPayload({ reply_message: reply }, e.currentTarget, "Resuming…");
    });

    // -----------------------------------------------------------------------
    // ALWAYS-ON SERVICE & PUSH ALERTS MODAL
    // -----------------------------------------------------------------------
    function closeAlertsModal() { closeModal(alertsModal); }
    document.getElementById("btnCloseAlerts").addEventListener("click", closeAlertsModal);
    alertsModal.addEventListener("click", (e) => { if (e.target === alertsModal) closeAlertsModal(); });
    document.getElementById("btnAlertsModal").addEventListener("click", async () => {
      openModal(alertsModal, closeAlertsModal);
      await fetchNotificationsConfig();
    });

    function renderNotificationsState(data) {
      if (!data) return;
      notificationsData = data;
      const cfg = data.config || {};
      const svc = data.service_status || {};
      const events = data.recent_events || [];

      const running = !!(svc.loaded && svc.state === "running");
      const navDot = document.getElementById("alertsServiceDot");
      navDot.className = "svc-dot " + (running ? "on" : "warn");

      const card = document.getElementById("alertsServiceCard");
      card.className = "service-card" + (running ? "" : " manual");

      const svcBadge = document.getElementById("alertsServiceBadge");
      const modalBadge = document.getElementById("alertsModalStatusBadge");
      if (running) {
        svcBadge.className = "badge b-pass";
        svcBadge.textContent = `RUNNING · PID ${svc.pid || "--"}`;
        modalBadge.className = "badge b-pass";
        modalBadge.textContent = "Always-On Active";
        document.getElementById("alertsServiceUrl").innerHTML =
          `Always-on HTTPS at <a href="${escHtml(svc.url || svc.localhost_url || "#")}" target="_blank" style="color:var(--cyan);font-weight:700;">${escHtml(svc.url || svc.localhost_url)}</a>`;
      } else {
        svcBadge.className = "badge b-warn";
        svcBadge.textContent = svc.installed ? "INSTALLED (STOPPED)" : "MANUAL MODE";
        modalBadge.className = "badge b-warn";
        modalBadge.textContent = "Manual Mode";
        document.getElementById("alertsServiceUrl").textContent =
          "Run the install script once to keep OrbitScan Studio + Push Alerts running automatically at login.";
      }
      document.getElementById("alertsServiceLogs").textContent = svc.log_out ? `Logs: ${svc.log_out}` : "";

      document.getElementById("notifEnabled").checked = !!cfg.enabled;
      document.getElementById("notifMacos").checked = !!cfg.macos_alerts;
      document.getElementById("notifNeedHelp").checked = !!cfg.notify_need_help;
      document.getElementById("notifHandoff").checked = !!cfg.notify_handoff;
      document.getElementById("notifNtfyTopic").value = cfg.ntfy_topic || "";
      document.getElementById("notifNtfyServer").value = cfg.ntfy_server || "https://ntfy.sh";
      document.getElementById("notifWebhookUrl").value = cfg.webhook_url || "";

      document.getElementById("alertsRecentCount").textContent = `${events.length} event${events.length === 1 ? "" : "s"}`;
      const logList = document.getElementById("alertsRecentList");
      if (!events.length) {
        logList.innerHTML = `<div style="font-size:11.5px;color:var(--muted);text-align:center;padding:10px;">No alerts fired yet. Click "Send Test Alert" to verify macOS &amp; iPhone push.</div>`;
      } else {
        logList.innerHTML = events.slice(0, 12).map(ev => {
          const tCls = (ev.event_type === "extension_error" || ev.event_type === "recon_failed") ? "b-reject"
            : ev.event_type === "need_help" ? "b-warn"
            : ev.event_type === "test" ? "b-a" : "b-pass";
          return `
            <div class="alert-log-item">
              <div style="min-width:0;">
                <div class="row-auto" style="gap:6px;">
                  <span class="badge ${tCls}">${escHtml(ev.event_type)}</span>
                  <b style="font-size:11.5px;">${escHtml(ev.title)}</b>
                </div>
                <div style="color:var(--muted);margin-top:2px;font-size:11px;">${escHtml(ev.body)}</div>
              </div>
              <span style="font-size:10.5px;color:var(--muted);white-space:nowrap;">${escHtml((ev.timestamp || "").replace("T", " ").slice(11, 19))}</span>
            </div>
          `;
        }).join("");
      }
    }

    async function fetchNotificationsConfig() {
      try {
        const res = await fetch("/api/notifications/config");
        if (!res.ok) return;
        renderNotificationsState(await res.json());
      } catch (err) {
        console.warn("Notifications config fetch failed:", err);
      }
    }

    document.getElementById("btnCopyInstallCmd").addEventListener("click", async () => {
      const cmd = notificationsData?.service_status?.install_command || "bash tools/service/install_service.sh";
      try {
        await navigator.clipboard.writeText(cmd);
        showToast("Copied install command", cmd, "ok");
      } catch (_) {
        showToast("Install command", cmd, "info", 7000);
      }
    });

    document.getElementById("btnSaveNotifConfig").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Saving…", async () => {
      const payload = {
        enabled: document.getElementById("notifEnabled").checked,
        macos_alerts: document.getElementById("notifMacos").checked,
        notify_need_help: document.getElementById("notifNeedHelp").checked,
        notify_handoff: document.getElementById("notifHandoff").checked,
        ntfy_topic: document.getElementById("notifNtfyTopic").value.trim(),
        ntfy_server: document.getElementById("notifNtfyServer").value.trim() || "https://ntfy.sh",
        webhook_url: document.getElementById("notifWebhookUrl").value.trim(),
      };
      const res = await fetch("/api/notifications/config", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Could not save settings", err.detail || res.statusText, "error");
        return;
      }
      renderNotificationsState(await res.json());
      showToast("Alert settings saved", "Preferences persisted for Always-On background alerts.", "ok");
    }));

    document.getElementById("btnSendTestAlert").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Sending…", async () => {
      const res = await fetch("/api/notifications/test", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Test alert failed", err.detail || res.statusText, "error");
        return;
      }
      const out = await res.json();
      if (notificationsData) {
        notificationsData.recent_events = out.recent_events || [];
        renderNotificationsState(notificationsData);
      }
      showToast("Test alert sent", "Check macOS Notification Center (and ntfy if configured).", "ok");
    }));

    document.getElementById("btnClearAlertLog")?.addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Clearing…", async () => {
      const res = await fetch("/api/notifications/clear", { method: "POST" });
      if (!res.ok) {
        showToast("Could not clear alerts", `HTTP ${res.status}`, "error");
        return;
      }
      const out = await res.json();
      if (notificationsData) {
        notificationsData.recent_events = out.recent_events || [];
        renderNotificationsState(notificationsData);
      }
      showToast("Alert history cleared", "Recent alert log is now empty.", "ok", 2800);
    }));

    // -----------------------------------------------------------------------
    // PUBLIC OSS CONFIG, UNIFIED CONNECTIONS, COOKIE AUTH & PHYSICAL RIG BUTTON
    // -----------------------------------------------------------------------
    function closeConnectionsModal() { closeModal(connectionsModal); }
    function refreshPairedDevices() {
      return fetchPairedDevices(document.getElementById("connPairedDevicesList"), {
        toastFn: showToast,
        onRevoked: () => refreshPairedDevices(),
      });
    }
    document.getElementById("btnRefreshPairedDevices")?.addEventListener("click", () => refreshPairedDevices());
    function openConnectionsModal() {
      openModal(connectionsModal, closeConnectionsModal);
      refreshPairedDevices();
      if (publicConfig?.auth_required) {
        refreshSessionPairQr({ force: true });
      }
    }
    function openConnectionDiagnostics() {
      openConnectionsModal();
      fetchRigStatusOnce();
      refreshSystemNetworkInfo();
      runConnectionDiagnostics(document.getElementById("btnConnDiagnostics"));
    }
    document.getElementById("btnCloseConnections").addEventListener("click", closeConnectionsModal);
    connectionsModal.addEventListener("click", (e) => { if (e.target === connectionsModal) closeConnectionsModal(); });
    document.getElementById("btnConnectionsModal").addEventListener("click", () => {
      openConnectionsModal();
      const body = connectionsModal.querySelector(".alerts-body");
      if (body) body.scrollTop = 0;
      fetchRigStatusOnce();
      refreshSystemNetworkInfo();
    });

    async function fetchPublicConfig() {
      try {
        const res = await fetch("/api/config/public");
        if (!res.ok) return;
        const cfg = await res.json();
        publicConfig = cfg;

        document.getElementById("footerVersion").textContent = `${cfg.project_name || "OrbitScan Studio"} v${cfg.version || "0.3.0"}`;
        document.getElementById("footerLicense").textContent = `${cfg.license || "AGPL-3.0-or-later"} Open Source`;
        document.getElementById("footerHwLicense").textContent = `${cfg.hardware_license || "CERN-OHL-S v2"} Hardware`;

        const repoUrl = (cfg.repo_url || "https://github.com/hone1er/orbitscan-studio").replace(/\/+$/, "");
        const repoLink = document.getElementById("footerRepoLink");
        repoLink.href = repoUrl;
        repoLink.style.display = "inline-flex";
        const extDocs = document.getElementById("extDocsLink");
        if (extDocs) extDocs.href = `${repoUrl}/blob/main/docs/EXTENSIONS.md`;

        const donateLink = document.getElementById("footerDonateLink");
        const donateFallback = document.getElementById("footerDonateFallback");
        if (cfg.donation_url) {
          donateLink.href = cfg.donation_url;
          donateLink.style.display = "inline-flex";
          donateFallback.style.display = "none";
        } else {
          donateLink.style.display = "none";
          donateFallback.style.display = "inline-flex";
        }

        const authBadge = document.getElementById("connAuthBadge");
        const authDrawer = document.getElementById("connAuthDrawer");
        if (cfg.auth_required) {
          authBadge.className = authSignedIn ? "badge b-pass" : "badge b-warn";
          authBadge.textContent = authSignedIn ? "Signed In (Cookie ✓)" : "Token Required";
          if (!authSignedIn) authDrawer.open = true;
        } else {
          authBadge.className = "badge b-pass";
          authBadge.textContent = "Open LAN";
        }
        syncTransportUI();
      } catch (_) {}
    }

    document.getElementById("footerDonateFallback").addEventListener("click", () => {
      showToast("Support OrbitScan Studio", "Set ORBITSCAN_DONATION_URL in .env or see .github/FUNDING.yml to link your sponsor page.", "info", 5500);
    });

    document.getElementById("btnSaveApiToken").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Signing in…", async () => {
      const val = document.getElementById("connApiTokenInput").value.trim();
      if (!val) {
        showToast("Enter API token", "Paste your ORBITSCAN_API_TOKEN to sign in.", "warn");
        return;
      }
      const res = await fetch("/api/auth/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: val }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: "Invalid API token" }));
        showToast("Sign-in failed", err.detail || `HTTP ${res.status}`, "error");
        return;
      }
      authSignedIn = true;
      pairQrAuthBlocked = false;
      document.getElementById("connApiTokenInput").value = "";
      showToast("Signed in via HttpOnly cookie", "Reloading your project, extensions, and live events…", "ok");
      await fetchPublicConfig();
      await openCurrentOrLatestProject();
      await Promise.all([fetchPrinters(), fetchExtensions(), fetchNotificationsConfig(), fetchRigStatusOnce()]);
      connectRigEventsSSE();
      refreshSessionPairQr({ force: true });
      refreshPairedDevices();
    }));

    document.getElementById("btnClearApiToken").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Signing out…", async () => {
      document.getElementById("connApiTokenInput").value = "";
      await fetch("/api/auth/logout", { method: "POST" }).catch(() => {});
      authSignedIn = false;
      clearSessionPairCode();
      showToast("Signed out", "Session cookie cleared.", "warn");
      await fetchPublicConfig();
      refreshPairedDevices();
    }));

    document.getElementById("btnCopyBenchUrl").addEventListener("click", async () => {
      const url = document.getElementById("connBenchUrl").textContent.trim();
      if (!url || url.startsWith("Detecting") || url.startsWith("USB-C waiting")) {
        showToast("No active Bench URL yet", "Plug USB-C + tap Trust on iPhone (Hotspot optional) or switch to Wi-Fi.", "warn");
        return;
      }
      try {
        await navigator.clipboard.writeText(url);
        showToast("Copied Bench URL", url, "ok");
      } catch (_) {
        showToast("Bench URL", url, "info", 6000);
      }
    });

    // -----------------------------------------------------------------------
    // TRANSPORT SWITCHER (Wi-Fi / USB-C Direct / .local) & DIAGNOSTICS
    // -----------------------------------------------------------------------

    function getTransportPhoneUrl(transport, info) {
      if (!info) return "";
      const tObj = info.transports?.[transport];
      if (tObj && tObj.phone_url) return tObj.phone_url;
      if (transport === "usb") return info.usb_phone_url || "";
      if (transport === "mdns") return info.bench_phone_url || (info.mdns_url ? `${info.mdns_url}/phone` : "");
      return info.bench_phone_ip_url || (info.base_url ? `${info.base_url}/phone` : "");
    }

    const phoneConnectLogic = window.OrbitScanPhoneConnect || {};
    let prevObservedUsbIp = null;
    let hasObservedNetOnce = false;
    let usbAutoSwitchBanner = null;
    let serverEpochOffsetSec = 0;
    let wifiQrShownEpoch = null;
    let wifiQrShownAtMs = 0;
    let wifiHangCurrentlyVisible = false;
    let wifiHangTimerId = null;

    function currentServerEpoch() {
      return (Date.now() / 1000) + serverEpochOffsetSec;
    }

    function renderUsbAutoNotice() {
      const ids = ["sidebarUsbAutoNotice", "onboardUsbAutoNotice", "connUsbAutoNotice"];
      ids.forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        if (usbAutoSwitchBanner?.kind === "usb_auto" && activeTransport === "usb") {
          el.className = "usb-auto-notice";
          el.style.display = "flex";
          el.innerHTML = `
            <span><b>⚡ USB-C connected</b> — switched automatically to USB-C Direct.</span>
            <button type="button" class="sm ghost btn-back-to-wifi" style="font-size:11px;padding:3px 8px;flex-shrink:0;">Back to Wi-Fi</button>
          `;
          el.querySelector(".btn-back-to-wifi")?.addEventListener("click", () => {
            setActiveTransport("wifi", { userInitiated: true });
          });
        } else if (usbAutoSwitchBanner?.kind === "wifi_return" && activeTransport === "wifi") {
          el.className = "usb-auto-notice returned";
          el.style.display = "flex";
          el.innerHTML = `
            <span>USB-C unplugged — switched back to Wi-Fi.</span>
            <button type="button" class="sm ghost btn-dismiss-usb-notice" style="font-size:10.5px;padding:2px 7px;flex-shrink:0;">Dismiss</button>
          `;
          el.querySelector(".btn-dismiss-usb-notice")?.addEventListener("click", () => {
            usbAutoSwitchBanner = null;
            renderUsbAutoNotice();
          });
        } else {
          el.style.display = "none";
          el.innerHTML = "";
        }
      });
    }

    function hideWifiHangHelp() {
      if (wifiHangTimerId) {
        clearTimeout(wifiHangTimerId);
        wifiHangTimerId = null;
      }
      wifiHangCurrentlyVisible = false;
      ["wifiHangHelp", "onboardWifiHangHelp", "connWifiHangHelp"].forEach(id => {
        const el = document.getElementById(id);
        if (el) {
          el.style.display = "none";
          el.innerHTML = "";
        }
      });
    }

    function markWifiQrShown() {
      wifiQrShownEpoch = currentServerEpoch();
      wifiQrShownAtMs = Date.now();
      hideWifiHangHelp();
      updateWifiHangTimer();
    }

    function renderWifiHangHelp(state) {
      const boxes = ["wifiHangHelp", "onboardWifiHangHelp", "connWifiHangHelp"]
        .map(id => document.getElementById(id))
        .filter(Boolean);
      if (!state || state.kind === "hidden" || state.kind === "waiting") {
        boxes.forEach(el => {
          el.style.display = "none";
          el.innerHTML = "";
        });
        wifiHangCurrentlyVisible = false;
        return;
      }
      wifiHangCurrentlyVisible = true;
      let html = "";
      if (state.kind === "finish_on_phone") {
        html = `
          <div style="font-weight:800;color:#34d399;">${escHtml(state.headline)}</div>
          <div style="font-size:11px;line-height:1.45;color:#d1fae5;">${escHtml(state.next_step)}</div>
        `;
      } else {
        const c = state.cause || {};
        html = `
          <div style="font-weight:800;color:#fbbf24;">${escHtml(c.title || "Wi-Fi connection stalled")}</div>
          <div style="font-size:11px;line-height:1.42;">${escHtml(c.summary || "")}</div>
          <div style="font-size:11px;line-height:1.42;color:#fef3c7;"><b>Next step:</b> ${escHtml(c.next_step || "")}</div>
          <div class="row-auto" style="gap:6px;flex-wrap:wrap;margin-top:2px;">
            <button type="button" class="sm primary btn-stall-usb" style="font-size:11px;padding:4px 9px;">⚡ Switch to USB-C</button>
            <button type="button" class="sm ghost btn-stall-diag" style="font-size:11px;padding:4px 9px;">Diagnostics</button>
          </div>
        `;
      }
      boxes.forEach(el => {
        el.className = state.kind === "finish_on_phone" ? "usb-tip-box" : "usb-tip-box waiting";
        el.style.display = "flex";
        el.innerHTML = html;
        el.querySelector(".btn-stall-usb")?.addEventListener("click", () => {
          setActiveTransport("usb", { userInitiated: true });
        });
        el.querySelector(".btn-stall-diag")?.addEventListener("click", openConnectionDiagnostics);
      });
    }

    function evaluateAndRenderWifiStall() {
      const phoneOnline = phoneOnlineOrReconnecting();
      const wifiSeenEpoch = systemNetInfo?.last_remote_by_transport?.wifi?.seen_epoch ?? null;
      const elapsedMs = wifiQrShownAtMs ? Math.max(0, Date.now() - wifiQrShownAtMs) : 0;
      const evalFn = phoneConnectLogic.evaluateWifiStallState;
      const state = typeof evalFn === "function"
        ? evalFn({
            activeTransport,
            phoneOnline,
            qrShownEpoch: wifiQrShownEpoch,
            wifiSeenEpoch,
            elapsedMs,
            stallThresholdMs: 20000,
            alreadyVisible: wifiHangCurrentlyVisible,
            likelyCause: systemNetInfo?.likely_wifi_cause || null,
            probeInfo: systemNetInfo || {},
          })
        : { kind: "hidden" };
      renderWifiHangHelp(state);
      return state;
    }

    function updateWifiHangTimer() {
      const phoneOnline = phoneOnlineOrReconnecting();
      const onWifiMode = activeTransport === "wifi" || activeTransport === "mdns";
      if (!onWifiMode || phoneOnline) {
        hideWifiHangHelp();
        return;
      }
      if (!wifiQrShownAtMs) {
        wifiQrShownEpoch = currentServerEpoch();
        wifiQrShownAtMs = Date.now();
      }
      const state = evaluateAndRenderWifiStall();
      if (state.kind === "waiting") {
        if (wifiHangTimerId) return;
        const remaining = Math.max(250, 20000 - Math.max(0, Date.now() - wifiQrShownAtMs));
        wifiHangTimerId = setTimeout(() => {
          wifiHangTimerId = null;
          evaluateAndRenderWifiStall();
        }, remaining);
      } else if (wifiHangTimerId) {
        clearTimeout(wifiHangTimerId);
        wifiHangTimerId = null;
      }
    }

    let pairQrNonce = 0;
    let pairQrExpiresAt = 0;
    let pairQrError = false;
    let pairQrAuthBlocked = false;
    let pairQrExpireTimer = null;

    function clearSessionPairCode() {
      pairQrExpiresAt = 0;
      pairQrError = false;
      if (pairQrExpireTimer) {
        clearTimeout(pairQrExpireTimer);
        pairQrExpireTimer = null;
      }
      updatePairCodeUI();
    }

    function updatePairCodeUI() {
      const box = document.getElementById("qrPairCodeStatus");
      const note = document.getElementById("qrPairCodeNote");
      const btn = document.getElementById("btnRefreshPairCode");
      if (!box || !note) return;
      const usbReady = Boolean(systemNetInfo?.usb_ip);
      const isUsbWaiting = activeTransport === "usb" && !usbReady;
      const show = Boolean(publicConfig?.auth_required && currentSession?.id && !isUsbWaiting);
      box.style.display = show ? "flex" : "none";
      if (!show) return;
      const isLive = Boolean(!pairQrError && Date.now() < pairQrExpiresAt);
      if (isLive) {
        note.textContent = "1-scan pairing active (2 min)";
        note.style.color = "var(--cyan)";
        if (btn) btn.textContent = "↻ Refresh";
      } else if (pairQrAuthBlocked) {
        note.textContent = "Sign in to enable 1-scan QR pairing";
        note.style.color = "var(--muted)";
        if (btn) btn.textContent = "Refresh QR";
      } else {
        note.textContent = "Pairing code expired — refresh QR";
        note.style.color = "#fbbf24";
        if (btn) btn.textContent = "Refresh QR";
      }
    }

    function refreshSessionPairQr({ force = false } = {}) {
      if (!publicConfig?.auth_required || !currentSession?.id) {
        clearSessionPairCode();
        return;
      }
      if (!force && !pairQrError && Date.now() < (pairQrExpiresAt - 5000)) {
        updatePairCodeUI();
        return;
      }
      pairQrNonce += 1;
      pairQrError = false;
      pairQrAuthBlocked = false;
      const ttlMs = 120000;
      pairQrExpiresAt = Date.now() + ttlMs;
      if (pairQrExpireTimer) clearTimeout(pairQrExpireTimer);
      pairQrExpireTimer = setTimeout(() => {
        pairQrExpireTimer = null;
        pairQrExpiresAt = 0;
        updatePairCodeUI();
      }, ttlMs);
      syncTransportUI();
    }

    function syncTransportUI() {
      const usbMeta = getUsbStatusMeta(systemNetInfo);
      const usbReady = Boolean(systemNetInfo?.usb_ip);
      const isUsbWaiting = activeTransport === "usb" && !usbReady;

      const cue = document.getElementById("phoneReadinessCue");
      if (cue && !lastPhoneConnected) {
        if (usbReady) {
          cue.className = "badge b-pass";
          cue.textContent = "USB-C Instant Link ✓";
        } else if (systemNetInfo?.lan_ip && systemNetInfo.lan_ip !== "127.0.0.1") {
          cue.className = "badge b-a";
          cue.textContent = "Wi-Fi Ready";
        }
      }

      document.querySelectorAll(".transport-btn").forEach(btn => {
        const t = btn.dataset.transport;
        btn.classList.toggle("active", t === activeTransport);
        btn.classList.toggle("usb-active", t === "usb" && usbReady);
      });

      ["sidebarUsbBadge", "onboardUsbBadge", "connUsbBadge"].forEach(id => {
        const el = document.getElementById(id);
        if (el) {
          el.className = usbMeta.badgeCls;
          el.textContent = usbMeta.badgeText;
        }
      });

      renderUsbAutoNotice();

      ["sidebarUsbTip", "onboardUsbTip", "connUsbTip"].forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        if (activeTransport === "usb" || (!usbReady && systemNetInfo?.usb_device_connected)) {
          el.style.display = "block";
          el.className = "usb-tip-box" + (usbMeta.waiting ? " waiting" : "");
          el.innerHTML = usbMeta.tipHtml;
        } else {
          el.style.display = "none";
        }
      });

      const qrPhone = document.getElementById("qrPhone");
      const qrPhonePh = document.getElementById("qrPhoneUsbPlaceholder");
      const obQr = document.getElementById("onboardQrImg");
      const obPh = document.getElementById("onboardQrUsbPlaceholder");
      const connQr = document.getElementById("connBenchQrImg");
      const connPh = document.getElementById("connBenchUsbPlaceholder");

      if (isUsbWaiting) {
        if (qrPhone) { qrPhone.style.display = "none"; qrPhone.removeAttribute("src"); }
        if (qrPhonePh) qrPhonePh.style.display = "flex";
        if (obQr) { obQr.style.display = "none"; obQr.removeAttribute("src"); }
        if (obPh) obPh.style.display = "flex";
        if (connQr) { connQr.style.display = "none"; connQr.removeAttribute("src"); }
        if (connPh) connPh.style.display = "flex";

        const waitMsg = systemNetInfo?.usb_device_connected
          ? "USB-C waiting for 169.254.x.x / 172.20.10.x — tap Trust on iPhone (Hotspot optional)"
          : "USB-C waiting for 169.254.x.x / 172.20.10.x — plug USB-C + tap Trust (Hotspot optional)";
        const lanHint = document.getElementById("lanUrlHint");
        const obUrl = document.getElementById("onboardBenchUrl");
        const connUrl = document.getElementById("connBenchUrl");
        const statusPh = document.getElementById("statusPhone");
        if (lanHint) lanHint.textContent = waitMsg;
        if (obUrl) obUrl.textContent = waitMsg;
        if (connUrl) connUrl.textContent = waitMsg;
        if (statusPh && !statusPh.classList.contains("online")) statusPh.textContent = "Waiting for USB-C iPhone link…";
      } else {
        if (qrPhonePh) qrPhonePh.style.display = "none";
        if (obPh) obPh.style.display = "none";
        if (connPh) connPh.style.display = "none";

        const benchQrSrc = `/api/bench-qr?transport=${encodeURIComponent(activeTransport)}`;
        const useServerPairQr = Boolean(publicConfig?.auth_required && currentSession?.id && authSignedIn && !pairQrAuthBlocked);
        if (useServerPairQr && pairQrNonce === 0) {
          pairQrNonce = 1;
          pairQrExpiresAt = Date.now() + 120000;
          if (pairQrExpireTimer) clearTimeout(pairQrExpireTimer);
          pairQrExpireTimer = setTimeout(() => {
            pairQrExpireTimer = null;
            pairQrExpiresAt = 0;
            updatePairCodeUI();
          }, 120000);
        }
        const sessionQrSrc = currentSession?.id
          ? `/api/qr?session_id=${encodeURIComponent(currentSession.id)}&transport=${encodeURIComponent(activeTransport)}${useServerPairQr ? `&pair=1&nonce=${encodeURIComponent(pairQrNonce)}` : ""}`
          : benchQrSrc;

        if (qrPhone) {
          qrPhone.style.display = "block";
          if (!qrPhone.dataset.pairBound) {
            qrPhone.dataset.pairBound = "1";
            qrPhone.addEventListener("load", () => {
              if (qrPhone.getAttribute("src")?.includes("pair=1")) {
                pairQrError = false;
                pairQrAuthBlocked = false;
                updatePairCodeUI();
              }
            });
            qrPhone.addEventListener("error", () => {
              if (qrPhone.getAttribute("src")?.includes("pair=1")) {
                pairQrError = true;
                pairQrAuthBlocked = true;
                pairQrExpiresAt = 0;
                updatePairCodeUI();
              }
            });
          }
          if (qrPhone.getAttribute("src") !== sessionQrSrc) qrPhone.src = sessionQrSrc;
        }
        if (obQr) {
          obQr.style.display = "block";
          if (obQr.getAttribute("src") !== benchQrSrc) obQr.src = benchQrSrc;
        }
        if (connQr) {
          connQr.style.display = "block";
          if (connQr.getAttribute("src") !== benchQrSrc) connQr.src = benchQrSrc;
        }

        const activeUrl = getTransportPhoneUrl(activeTransport, systemNetInfo);
        const isHotspotWifi = activeTransport === "wifi" && Boolean(systemNetInfo?.wifi_hotspot_active);
        const prefix = activeTransport === "usb"
          ? "USB-C URL"
          : (activeTransport === "mdns" ? ".local URL" : (isHotspotWifi ? "Wi-Fi (iPhone Hotspot)" : "Wi-Fi URL (https:// required)"));
        if (activeUrl) {
          const lanHint = document.getElementById("lanUrlHint");
          const obUrl = document.getElementById("onboardBenchUrl");
          const connUrl = document.getElementById("connBenchUrl");
          if (lanHint) lanHint.textContent = `${prefix}: ${activeUrl}`;
          if (obUrl) obUrl.textContent = activeUrl;
          if (connUrl) connUrl.textContent = activeUrl;
        }
      }

      updatePairCodeUI();
      updateWifiHangTimer();

      const printTransport = isUsbWaiting ? "wifi" : activeTransport;
      const connPrint = document.getElementById("connBenchQrPrintLink");
      if (connPrint) connPrint.href = `/api/bench-qr?transport=${encodeURIComponent(printTransport)}`;
      const sidePrint = document.getElementById("sidebarBenchQrPrintLink");
      if (sidePrint) sidePrint.href = `/api/bench-qr?transport=${encodeURIComponent(printTransport)}`;
    }

    async function refreshSystemNetworkInfo({ toastOnComplete = false, resetWifiTimer = false } = {}) {
      if (systemNetRefreshInFlight) return systemNetInfo;
      systemNetRefreshInFlight = true;
      try {
        const res = await fetch("/api/system");
        if (!res.ok) return null;
        const sys = await res.json();
        if (typeof sys.server_epoch === "number" && Number.isFinite(sys.server_epoch)) {
          serverEpochOffsetSec = sys.server_epoch - (Date.now() / 1000);
        }
        const prevUsb = hasObservedNetOnce ? prevObservedUsbIp : null;
        const nextUsb = sys.usb_ip || null;
        const decideFn = phoneConnectLogic.decideTransportTransition;
        const transition = typeof decideFn === "function"
          ? decideFn({
              activeTransport,
              userPickedTransport,
              prevUsbIp: prevUsb,
              usbIp: nextUsb,
              phoneOnline: phoneOnlineOrReconnecting(),
              captureActive: Boolean(autoScanRunning),
            })
          : { nextTransport: activeTransport, changed: false, autoSwitchedToUsb: false, autoReturnedToWifi: false };

        prevObservedUsbIp = nextUsb;
        const isFirstObservation = !hasObservedNetOnce;
        hasObservedNetOnce = true;
        systemNetInfo = sys;
        if (typeof renderReconPolyImpact === "function") renderReconPolyImpact();

        if (transition.changed) {
          activeTransport = transition.nextTransport;
          if (transition.autoSwitchedToUsb) {
            usbAutoSwitchBanner = { kind: "usb_auto", usbIp: nextUsb };
            hideWifiHangHelp();
          } else if (transition.autoReturnedToWifi) {
            usbAutoSwitchBanner = { kind: "wifi_return" };
            markWifiQrShown();
          }
        } else if ((isFirstObservation || resetWifiTimer) && (activeTransport === "wifi" || activeTransport === "mdns")) {
          wifiQrShownEpoch = currentServerEpoch();
          wifiQrShownAtMs = Date.now();
          if (resetWifiTimer) hideWifiHangHelp();
        }

        const badge = document.getElementById("engineBadge");
        if (badge) {
          badge.className = "status-chip " + (sys.swift_engine_ready ? "ok" : "bad");
          badge.innerHTML = `<span class="dot-sm"></span>${sys.swift_engine_ready ? "GPU Ready" : "Swift Engine Missing"}`;
        }
        syncTransportUI();
        if (transition.autoSwitchedToUsb && !toastOnComplete) {
          showToast("USB-C Connected ✓", `Switched QR code to USB-C Direct (${sys.usb_ip}). Click Back to Wi-Fi anytime.`, "ok");
        } else if (transition.autoReturnedToWifi && !toastOnComplete) {
          showToast("USB-C Unplugged", "Switched QR code back to Wi-Fi.", "info");
        } else if (toastOnComplete) {
          showToast(
            sys.usb_ip ? "USB-C Direct Ready" : "Network Interfaces Refreshed",
            sys.usb_ip ? `Detected iPhone USB-C at ${sys.usb_ip}` : `Wi-Fi LAN IP: ${sys.lan_ip || "127.0.0.1"}`,
            sys.usb_ip ? "ok" : "info"
          );
        }
        return sys;
      } catch (_) {
        return null;
      } finally {
        systemNetRefreshInFlight = false;
      }
    }
    const fetchSystemInfo = refreshSystemNetworkInfo;

    function setActiveTransport(transport, { userInitiated = false } = {}) {
      if (!["wifi", "usb", "mdns"].includes(transport)) return;
      if (userInitiated) {
        userPickedTransport = true;
        usbAutoSwitchBanner = null;
      }
      activeTransport = transport;
      if (transport === "wifi" || transport === "mdns") {
        markWifiQrShown();
      } else {
        hideWifiHangHelp();
      }
      syncTransportUI();
      if (transport === "usb") {
        refreshSystemNetworkInfo();
      }
    }

    document.querySelectorAll(".transport-btn").forEach(btn => {
      btn.addEventListener("click", () => setActiveTransport(btn.dataset.transport || "wifi", { userInitiated: true }));
    });
    document.getElementById("btnSidebarConnHelp")?.addEventListener("click", openConnectionDiagnostics);
    document.getElementById("btnRefreshPairCode")?.addEventListener("click", () => refreshSessionPairQr({ force: true }));
    document.getElementById("btnSidebarRefreshNet")?.addEventListener("click", (e) => withButtonBusy(e.currentTarget, "…", async () => {
      await refreshSystemNetworkInfo({ toastOnComplete: true, resetWifiTimer: true });
      if (publicConfig?.auth_required) refreshSessionPairQr({ force: true });
    }));
    document.getElementById("btnOnboardRefreshNet")?.addEventListener("click", (e) => withButtonBusy(e.currentTarget, "…", () => refreshSystemNetworkInfo({ toastOnComplete: true, resetWifiTimer: true })));
    document.getElementById("btnConnRefreshNet")?.addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Refreshing…", async () => {
      await refreshSystemNetworkInfo({ toastOnComplete: true, resetWifiTimer: true });
      if (publicConfig?.auth_required) refreshSessionPairQr({ force: true });
    }));

    const MACOS_FIREWALL_FIX_CMD = 'sudo /usr/libexec/ApplicationFirewall/socketfilterfw --setstealthmode off && open "x-apple.systempreferences:com.apple.Network-Settings.extension?Firewall"';

    function renderDiagnosticsHtml(d) {
      const probes = d.listener_probes || {};
      const probeHtml = Object.entries(probes).map(([host, ok]) =>
        `<span class="badge ${ok ? "b-pass" : "b-reject"}" style="margin:2px 4px 2px 0;">${escHtml(host)}:${escHtml(d.port)} ${ok ? "✓" : "✕"}</span>`
      ).join("") || `<span style="color:var(--muted);">No probes</span>`;

      const fwNeedsAction = Boolean(d.stealth_mode === true || (d.firewall_enabled === true && d.python_fw_allowed !== true));
      const fwText = d.firewall_enabled === true
        ? (d.python_fw_allowed === true ? "Enabled · Python Allowed ✓" : "Enabled (Python rule not found)")
        : (d.firewall_enabled === false ? "Disabled ✓" : "N/A");
      const stealthText = d.stealth_mode === true ? "Stealth ON ⚠" : (d.stealth_mode === false ? "Stealth Off ✓" : "N/A");
      const fwCls = fwNeedsAction ? "color:#fbbf24;" : "color:#34d399;";

      const wifiClient = d.last_remote_by_transport?.wifi || null;
      const usbClient = d.last_remote_by_transport?.usb || null;
      const remotePhoneHtml = d.phone_reached_over_wifi && wifiClient
        ? `<span style="color:#34d399;">Wi-Fi Reached ✓ (${escHtml(wifiClient.ip)} at ${escHtml(wifiClient.seen_at || "")})</span>`
        : `<span style="color:#fbbf24;">No phone has reached this Mac over Wi-Fi yet</span>${usbClient ? `<div style="font-size:10.5px;color:#34d399;margin-top:2px;">USB-C Reached ✓ (${escHtml(usbClient.ip)})</div>` : ""}`;

      const usbText = d.usb_ip
        ? `Active (${escHtml(d.usb_ip)}) ✓`
        : (d.usb_device_connected ? "Plugged in — tap Trust (Hotspot optional)" : "Not detected");
      const usbMuxText = d.usbmuxd_available ? "usbmuxd ready" : "usbmuxd inactive";

      const missingSans = Array.isArray(d.missing_cert_sans) ? d.missing_cert_sans : [];
      const sanCount = Array.isArray(d.cert_sans) ? d.cert_sans.length : 0;
      const sanHtml = d.protocol !== "https"
        ? "HTTP mode (no TLS cert)"
        : (missingSans.length
            ? `<span style="color:#fbbf24;">Missing SANs: ${escHtml(missingSans.join(", "))}</span>`
            : `<span style="color:#34d399;">All active IPs in TLS cert (${sanCount} SANs) ✓</span>`);

      const wifiBlockedOrRisk = Boolean(
        fwNeedsAction
        || !d.phone_reached_over_wifi
        || (d.lan_ip && probes[d.lan_ip] === false)
      );
      const fastestFixBanner = (!d.usb_ip && wifiBlockedOrRisk)
        ? `<div class="diag-rec" style="border-color:rgba(16,185,129,0.45);background:rgba(16,185,129,0.1);color:#d1fae5;">
             <b style="color:#34d399;">⚡ Quick Escape Hatch:</b> Plug in USB-C (connects in 2 seconds) to bypass Wi-Fi and LAN packet filters, or join your Mac's Wi-Fi to your iPhone's Personal Hotspot.
           </div>`
        : "";

      const splitFn = phoneConnectLogic.splitDiagnosticsRecommendations;
      const split = typeof splitFn === "function"
        ? splitFn(d)
        : { primary: (Array.isArray(d.recommendations) && d.recommendations[0]) || null, others: (Array.isArray(d.recommendations) ? d.recommendations.slice(1) : []) };

      const renderRecItem = (r, isPrimary = false) => {
        const showFwCopy = (r.id === "macos_firewall") && fwNeedsAction;
        return `
          <div class="diag-rec ${isPrimary ? "primary-cause" : (r.severity === "warn" ? "warn" : "")}">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;flex-wrap:wrap;">
              <div>
                ${isPrimary ? `<div style="margin-bottom:4px;"><span class="badge b-warn">Most Likely Cause</span></div>` : ""}
                <b>${r.severity === "warn" ? "⚠ " : "• "}${escHtml(r.title || "")}:</b> ${escHtml(r.detail || "")}
              </div>
              ${showFwCopy ? `<button type="button" class="sm ghost btn-copy-fw-fix" style="flex-shrink:0;">Copy Wi-Fi Firewall Fix</button>` : ""}
            </div>
          </div>
        `;
      };

      const primaryHtml = split.primary ? renderRecItem(split.primary, true) : "";
      const othersHtml = split.others.length
        ? `
          <details class="diag-other-details">
            <summary>
              <span>Other things to check (${split.others.length})</span>
              <span class="chev">▶</span>
            </summary>
            <div class="diag-other-body">
              ${split.others.map(r => renderRecItem(r, false)).join("")}
            </div>
          </details>
        `
        : "";
      const recsHtml = primaryHtml + othersHtml;

      const statusBadgeHtml = d.phone_reached_over_wifi
        ? `<span class="badge b-pass">Wi-Fi Phone Verified ✓</span>`
        : `<span class="badge b-warn">Mac Local Only · No Wi-Fi Phone Yet</span>`;

      return `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
          <b style="color:var(--cyan);">Connection Diagnostics (${escHtml((d.protocol || "https").toUpperCase())} · Port ${escHtml(d.port)})</b>
          ${statusBadgeHtml}
        </div>
        ${fastestFixBanner}
        <div class="diag-grid">
          <div class="diag-cell">
            <span class="k">Remote Phone Reachability</span>
            <div class="v">${remotePhoneHtml}</div>
          </div>
          <div class="diag-cell">
            <span class="k">Mac Local Listener Probes</span>
            <div class="v">${probeHtml}</div>
          </div>
          <div class="diag-cell">
            <span class="k">Firewall / Stealth</span>
            <div class="v" style="${fwCls}">${escHtml(fwText)} · ${escHtml(stealthText)}</div>
            ${d.pf_custom_anchors ? `<div style="font-size:10.5px;color:#fbbf24;margin-top:2px;">Custom pf firewall configured (may block port ${escHtml(d.port)})</div>` : ""}
          </div>
          <div class="diag-cell">
            <span class="k">USB-C Direct Link</span>
            <div class="v">${usbText}</div>
            <div style="font-size:10.5px;color:var(--muted);">${escHtml(usbMuxText)}</div>
          </div>
          <div class="diag-cell">
            <span class="k">TLS Certificate SANs</span>
            <div class="v">${sanHtml}</div>
          </div>
        </div>
        <div style="display:flex;flex-direction:column;gap:6px;">${recsHtml}</div>
      `;
    }

    async function runConnectionDiagnostics(triggerBtn) {
      return withButtonBusy(triggerBtn, "Running Diagnostics…", async () => {
        const panels = ["connDiagPanel", "onboardDiagPanel"]
          .map(id => document.getElementById(id))
          .filter(Boolean);
        panels.forEach(p => {
          p.classList.add("show");
          p.innerHTML = `<div style="color:var(--muted);">Probing local listeners, TLS certificate SANs, macOS firewall, and USB-C interfaces…</div>`;
          if (p.offsetParent !== null) {
            try { p.scrollIntoView({ behavior: "smooth", block: "nearest" }); } catch (_) {}
          }
        });
        try {
          const res = await fetch("/api/network/diagnostics");
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const diag = await res.json();
          if (systemNetInfo) {
            systemNetInfo = {
              ...systemNetInfo,
              lan_ip: diag.lan_ip ?? systemNetInfo.lan_ip,
              usb_ip: diag.usb_ip ?? null,
              usb_device_connected: Boolean(diag.usb_device_connected),
              all_local_ips: diag.all_local_ips || systemNetInfo.all_local_ips || [],
              interfaces: diag.interfaces || systemNetInfo.interfaces || [],
            };
          }
          await refreshSystemNetworkInfo();
          const html = renderDiagnosticsHtml(diag);
          panels.forEach(p => {
            p.classList.add("show");
            p.innerHTML = html;
            p.querySelectorAll(".btn-copy-fw-fix").forEach(btn => {
              btn.addEventListener("click", async () => {
                try {
                  await navigator.clipboard.writeText(MACOS_FIREWALL_FIX_CMD);
                  showToast("Copied Wi-Fi Firewall Fix", "Paste in Terminal, or toggle Stealth Mode off in System Settings → Firewall.", "ok", 5500);
                } catch (_) {
                  showToast("Firewall Fix Command", MACOS_FIREWALL_FIX_CMD, "info", 7000);
                }
              });
            });
            if (p.offsetParent !== null) {
              requestAnimationFrame(() => {
                try { p.scrollIntoView({ behavior: "smooth", block: "end" }); } catch (_) {}
              });
            }
          });
          showToast(
            diag.usb_ip ? "Diagnostics: USB-C & LAN Checked" : "Connection Diagnostics Complete",
            diag.missing_cert_sans?.length ? "Restart server to include new IP in TLS cert." : "Check recommendations below if Safari hangs.",
            (diag.firewall_enabled || diag.stealth_mode || diag.missing_cert_sans?.length) ? "warn" : "ok"
          );
        } catch (err) {
          panels.forEach(p => {
            p.classList.add("show");
            p.innerHTML = `<div style="color:#fca5a5;">Diagnostics error: ${escHtml(err.message)}</div>`;
          });
          showToast("Diagnostics failed", err.message, "error");
        }
      });
    }
    document.getElementById("btnConnDiagnostics")?.addEventListener("click", (e) => runConnectionDiagnostics(e.currentTarget));
    document.getElementById("btnOnboardDiagnostics")?.addEventListener("click", (e) => runConnectionDiagnostics(e.currentTarget));

    async function discoverLanRigs(triggerBtn) {
      return withButtonBusy(triggerBtn, "Scanning LAN…", async () => {
        const listEl = document.getElementById("discoveredRigsList");
        listEl.style.display = "flex";
        listEl.innerHTML = `<div style="font-size:12px;color:var(--muted);padding:6px;">Probing orbitscan-rig.local &amp; local subnet…</div>`;
        try {
          const res = await fetch("/api/rig/discover", { method: "POST" });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const out = await res.json();
          const rigs = out.rigs || [];
          if (!rigs.length) {
            listEl.innerHTML = `<div style="font-size:12px;color:var(--muted);padding:6px;">No ESP32 rigs found (${out.scanned_count || 0} hosts checked in ${out.elapsed_ms || 0} ms). Power on the rig or follow the 3-step captive-portal guide below.</div>`;
            showToast("No LAN rigs found", "Verify the ESP32 is powered on and connected to Wi-Fi.", "warn");
            return;
          }
          listEl.innerHTML = "";
          rigs.forEach(r => {
            const row = document.createElement("div");
            row.className = "discovered-item";
            row.innerHTML = `
              <div style="min-width:0;">
                <div style="font-weight:700;font-size:12.5px;display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
                  <span>${escHtml(r.name ? `${r.name} (${r.hostname || r.url})` : (r.hostname || r.url))}</span>
                  ${r.fw_version ? `<span class="badge b-a">v${escHtml(r.fw_version)}</span>` : ""}
                  ${r.button_ready ? `<span class="badge b-pass">Button Ready ✓</span>` : ""}
                </div>
                <div style="font-size:11px;color:var(--muted);margin-top:2px;">
                  ${escHtml(r.url)} · ${escHtml(r.motor_type || "ESP32")}${r.rssi != null ? ` · ${r.rssi} dBm` : ""}${r.latency_ms != null ? ` · ${Math.round(r.latency_ms)} ms` : ""}
                </div>
              </div>
              <button type="button" class="sm primary">Connect</button>
            `;
            row.querySelector("button").addEventListener("click", (ev) => {
              document.getElementById("rigUrlInput").value = r.url;
              document.getElementById("connRigUrlInput").value = r.url;
              connectRig(r.url, ev.currentTarget);
            });
            listEl.appendChild(row);
          });
          showToast(`Found ${rigs.length} ESP32 Rig${rigs.length === 1 ? "" : "s"}`, `Scanned ${out.scanned_count || 0} hosts in ${out.elapsed_ms || 0} ms.`, "ok");
        } catch (err) {
          listEl.innerHTML = `<div style="font-size:12px;color:#fca5a5;padding:6px;">Discovery error: ${escHtml(err.message)}</div>`;
          showToast("Rig discovery failed", err.message, "error");
        }
      });
    }

    document.getElementById("btnDiscoverRigs").addEventListener("click", (e) => discoverLanRigs(e.currentTarget));
    document.getElementById("btnRigDiscoverSide").addEventListener("click", () => {
      openConnectionsModal();
      discoverLanRigs(document.getElementById("btnDiscoverRigs"));
    });
    document.getElementById("btnConnManualConnect").addEventListener("click", (e) => {
      const u = document.getElementById("connRigUrlInput").value.trim() || "http://orbitscan-rig.local";
      document.getElementById("rigUrlInput").value = u;
      connectRig(u, e.currentTarget);
    });

    async function saveRigName(rawName) {
      try {
        const res = await fetch("/api/rig/rename", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: String(rawName || "") }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Rename failed", err.detail || res.statusText, "error");
          return false;
        }
        const st = await res.json();
        renderRigState(st, null);
        showToast(st.name ? "Rig renamed" : "Rig name reset", st.name || "Using default rig label.", "ok");
        return true;
      } catch (err) {
        showToast("Rename failed", err.message, "error");
        return false;
      }
    }

    document.getElementById("btnConnSaveRigName")?.addEventListener("click", async () => {
      const inp = document.getElementById("connRigNameInput");
      if (inp) await saveRigName(inp.value);
    });
    document.getElementById("connRigNameInput")?.addEventListener("keydown", async (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        await saveRigName(e.currentTarget.value);
      }
    });
    const rigRenameInlineRow = document.getElementById("rigRenameInlineRow");
    const rigRenameInlineInput = document.getElementById("rigRenameInlineInput");
    document.getElementById("btnRigRenameInline")?.addEventListener("click", () => {
      if (!rigRenameInlineRow || !rigRenameInlineInput) return;
      const open = rigRenameInlineRow.style.display === "flex";
      rigRenameInlineRow.style.display = open ? "none" : "flex";
      if (!open) {
        rigRenameInlineInput.value = lastRigSnapshot?.name || "";
        rigRenameInlineInput.focus();
        rigRenameInlineInput.select();
      }
    });
    document.getElementById("btnRigRenameInlineCancel")?.addEventListener("click", () => {
      if (rigRenameInlineRow) rigRenameInlineRow.style.display = "none";
    });
    document.getElementById("btnRigRenameInlineSave")?.addEventListener("click", async () => {
      if (!rigRenameInlineInput) return;
      if (await saveRigName(rigRenameInlineInput.value) && rigRenameInlineRow) {
        rigRenameInlineRow.style.display = "none";
      }
    });
    rigRenameInlineInput?.addEventListener("keydown", async (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        if (await saveRigName(e.currentTarget.value) && rigRenameInlineRow) {
          rigRenameInlineRow.style.display = "none";
        }
      } else if (e.key === "Escape") {
        if (rigRenameInlineRow) rigRenameInlineRow.style.display = "none";
      }
    });
    document.getElementById("btnConnSimRig").addEventListener("click", (e) => connectRig("mock://simulator", e.currentTarget));

    // -----------------------------------------------------------------------
    // RIG ELEVATION PROFILE (COMPACT SERVO 1:1 vs AUTORIG XL PLANETARY NEMA 17)
    // -----------------------------------------------------------------------
    // Show the rig's own gear ratio. One that is not in the list gets its own entry, so it is never shown as another gearbox.
    function selectGearRatio(sel, ratio) {
      const near = [...sel.options].find((o) => Math.abs(Number(o.value) - ratio) / ratio < 0.02);
      if (near) { sel.value = near.value; return; }
      sel.add(new Option(`${ratio}:1`, String(ratio)));
      sel.value = String(ratio);
    }
    async function setRigProfile(profile, triggerBtn, ratioOverride = null) {
      const isXl = profile === "xl_450";
      const elevMode = isXl ? "stepper" : "servo";
      const ratio = isXl ? Number(ratioOverride || document.getElementById("xlGearRatioSelect")?.value || 10.0) : 1.0;
      const ratioLabel = Number.isInteger(ratio) ? `${ratio}:1` : `${ratio.toFixed(2).replace(/0$/, "")}:1`;
      const warnMsg = isXl
        ? `Only switch to AutoRig XL (Planetary NEMA 17 · ${ratioLabel} + 2nd TMC2209) if your rig physically has the planetary elevation stepper and 15° home microswitch — mismatching the drive mode or gear ratio can slam the phone arm into the frame! You must Home the arm after switching. Continue?`
        : "Only switch to Compact (Servo 1:1) if your rig physically uses a direct-drive hobby servo without the AutoRig XL planetary NEMA 17 gearbox — mismatching the drive mode can slam the phone arm into the frame! Continue?";
      if (!window.confirm(warnMsg)) {
        if (lastRigSnapshot) renderRigState(lastRigSnapshot, null);
        return;
      }
      const runSave = async () => {
        const res = await fetch("/api/rig/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            rig_profile: profile,
            elev_mode: elevMode,
            elevation_gear_ratio: ratio,
            confirm_hardware: true,
          }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Rig profile update failed", err.detail || res.statusText, "error");
          return;
        }
        const out = await res.json();
        renderRigState(out.rig || out, null);
        showToast(
          isXl ? `AutoRig XL (Planetary ${ratioLabel}) Selected` : "Compact (Servo 1:1) Selected",
          isXl ? "Stepper elevation mode active — Home the arm before scanning." : "Direct-drive servo elevation mode active.",
          "ok"
        );
      };
      if (triggerBtn) return withButtonBusy(triggerBtn, "Saving…", runSave);
      return runSave();
    }
    document.getElementById("btnRigProfileCompact").addEventListener("click", (e) => setRigProfile("compact", e.currentTarget));
    document.getElementById("btnRigProfileXl").addEventListener("click", (e) => setRigProfile("xl_450", e.currentTarget));
    document.getElementById("xlGearRatioSelect").addEventListener("change", (e) => setRigProfile("xl_450", null, Number(e.target.value)));
    document.getElementById("chkElevDirInvert").addEventListener("change", async (e) => {
      const chk = e.currentTarget;
      const nextVal = !!chk.checked;
      const warnMsg = `Toggle Invert Elevation Direction ${nextVal ? "ON" : "OFF"}? This reverses planetary stepper rotation and clears Arm Homed — remove your phone and verify with Test -2° Probe before homing. Continue?`;
      if (!window.confirm(warnMsg)) {
        chk.checked = !nextVal;
        return;
      }
      const res = await fetch("/api/rig/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ elev_dir_invert: nextVal, confirm_hardware: true }),
      });
      if (!res.ok) {
        chk.checked = !nextVal;
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Direction update failed", err.detail || res.statusText, "error");
        return;
      }
      const out = await res.json();
      renderRigState(out.rig || out, null);
      showToast(
        `Elevation Direction ${nextVal ? "Inverted" : "Normal"}`,
        "Test -2° Probe (no phone mounted) to confirm downward tilt before homing.",
        "ok"
      );
    });

    // -----------------------------------------------------------------------
    // MULTI-PRINTER REGISTRY, DEFAULT PERSISTENCE & BUILD-VOLUME FIT CHECKER
    // -----------------------------------------------------------------------
    function getActivePrinterObj() {
      return printersCatalog.find(p => p.id === activePrinterId) || printersCatalog[0] || null;
    }

    function readCustomVolume(fromConn = false) {
      const xId = fromConn ? "connCustomBedX" : "customBedX";
      const yId = fromConn ? "connCustomBedY" : "customBedY";
      const zId = fromConn ? "connCustomBedZ" : "customBedZ";
      const x = Math.max(50, Math.min(2000, Number(document.getElementById(xId)?.value) || 300));
      const y = Math.max(50, Math.min(2000, Number(document.getElementById(yId)?.value) || 300));
      const z = Math.max(50, Math.min(2000, Number(document.getElementById(zId)?.value) || 300));
      customPrinterVol = [x, y, z];
      ["customBedX", "connCustomBedX"].forEach(id => { const el = document.getElementById(id); if (el) el.value = String(x); });
      ["customBedY", "connCustomBedY"].forEach(id => { const el = document.getElementById(id); if (el) el.value = String(y); });
      ["customBedZ", "connCustomBedZ"].forEach(id => { const el = document.getElementById(id); if (el) el.value = String(z); });
      return customPrinterVol;
    }

    function populatePrinterSelects() {
      const grouped = new Map();
      printersCatalog.forEach(p => {
        const brand = p.brand || "Other";
        if (!grouped.has(brand)) grouped.set(brand, []);
        grouped.get(brand).push(p);
      });
      ["printerSelect", "connPrinterSelect", "onboardPrinterSelect", "modalPrintKitPrinterSelect"].forEach(selId => {
        const sel = document.getElementById(selId);
        if (!sel) return;
        sel.innerHTML = "";
        grouped.forEach((items, brand) => {
          const og = document.createElement("optgroup");
          og.label = brand;
          items.forEach(p => {
            const opt = document.createElement("option");
            opt.value = p.id;
            const bv = Array.isArray(p.build_volume_mm) ? p.build_volume_mm : [300, 300, 300];
            opt.textContent = `${p.name} (${bv[0]}×${bv[1]}×${bv[2]} mm)${p.id === defaultPrinterId ? " ★" : ""}`;
            og.appendChild(opt);
          });
          sel.appendChild(og);
        });
        sel.value = activePrinterId;
      });
    }

    function syncPrinterUI() {
      const p = getActivePrinterObj();
      if (!p) return;
      const isDefault = p.id === defaultPrinterId;
      const isCustom = p.id === "custom";
      const bv = isCustom ? customPrinterVol : (p.build_volume_mm || [300, 300, 300]);

      ["printerSelect", "connPrinterSelect", "onboardPrinterSelect", "modalPrintKitPrinterSelect"].forEach(id => {
        const el = document.getElementById(id);
        if (el && el.value !== p.id) el.value = p.id;
      });
      ["customPrinterRow", "connCustomPrinterRow"].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.style.display = isCustom ? "grid" : "none";
      });
      ["printerDefaultBadge", "connPrinterDefaultBadge", "onboardPrinterBadge"].forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        el.className = "badge " + (isDefault ? "b-pass" : "b-muted");
        el.textContent = isDefault ? "Default ✓" : "Preview";
      });

      const headerPill = document.getElementById("headerPrinterPill");
      if (headerPill) {
        headerPill.textContent = `🖨 ${p.name} · ${bv[0]}×${bv[1]}×${bv[2]} mm`;
      }
      const volLine = document.getElementById("printerVolumeLine");
      if (volLine) {
        const xlTag = p.can_print_xl_rig_modular ? " · Modular XL Rig ✓" : "";
        volLine.textContent = `Bed: ${bv[0]} × ${bv[1]} × ${bv[2]} mm${xlTag}`;
      }
      const connNotes = document.getElementById("connPrinterNotes");
      if (connNotes) {
        const parts = [
          `Build volume: ${bv[0]} × ${bv[1]} × ${bv[2]} mm`,
          p.can_print_compact_rig ? "Compact Rig ✓" : "Compact Rig too large",
          p.can_print_xl_rig_modular ? "AutoRig XL Modular STLs ✓" : "AutoRig XL needs ≥220×220 mm bed",
          p.notes || null,
        ].filter(Boolean);
        connNotes.textContent = parts.join(" · ");
      }
      fetchPrintKits();
    }

    let _printKitsReqSeq = 0;
    // Which computer opens the plates. Until Studio has answered, assume this one, through a link.
    let slicerClientIsLocal = false;
    let detectedLocalSlicers = [];
    let remoteDeepLinkSlicers = [{ id: "bambu_studio", name: "Bambu Studio" }];
    let lastDeepLinkDownload = null; // { url, filename } of the last plate handed to Bambu Studio

    let activePrintKitFilter = "all";
    let lastPrintKitsResponse = null;
    let lastPrintKitsQuery = "";

    function kitMatchesFilter(kitId, filter) {
      const id = String(kitId || "");
      if (!filter || filter === "all") return true;
      if (filter === "manual") return id.includes("_manual");
      if (filter === "motorized") return id.includes("_motorized");
      if (filter === "upgrade") return id.endsWith("_upgrade");
      if (filter === "compact") return id.startsWith("compact_");
      if (filter === "xl") return id.startsWith("xl_");
      return true;
    }

    function setPrintKitFilter(filter) {
      activePrintKitFilter = filter || "all";
      document.querySelectorAll("#printKitFilterBar .kit-filter-pill").forEach(btn => {
        const isAct = btn.dataset.kitFilter === activePrintKitFilter;
        btn.classList.toggle("active", isAct);
        btn.setAttribute("aria-selected", isAct ? "true" : "false");
      });
      const modalList = document.getElementById("printModalKitsList");
      if (modalList && lastPrintKitsResponse) {
        renderPrintKits(modalList, lastPrintKitsResponse.kits || [], lastPrintKitsQuery, activePrintKitFilter);
      }
    }

    document.querySelectorAll("#printKitFilterBar .kit-filter-pill").forEach(btn => {
      btn.addEventListener("click", () => setPrintKitFilter(btn.dataset.kitFilter || "all"));
    });

    /** What the slicer badge and menu say. A server's own slicers mean nothing to a browser elsewhere. */
    function slicerChoices(clientIsLocal, slicers, deepLinkSlicers) {
      const installed = clientIsLocal ? slicers.find(s => s.installed) : null;
      if (installed) {
        return {
          badge: { cls: "b-pass", text: `${installed.name} Ready ✓` },
          options: [
            { value: "auto", label: `Auto (${installed.name})` },
            ...slicers.map(s => ({ value: s.id, label: s.installed ? `${s.name} ✓` : `${s.name} (not found)` })),
          ],
        };
      }
      return {
        badge: clientIsLocal
          ? { cls: "b-muted", text: "Bambu Studio (Deep Link / .3mf)" }
          : { cls: "b-a", text: "Bambu Studio (This Computer) ✓" },
        options: [
          ...deepLinkSlicers.map(s => ({ value: s.id, label: `${s.name} (This Computer)` })),
          { value: "download", label: "Download .3mf File" },
        ],
      };
    }

    async function fetchLocalSlicers() {
      try {
        const res = await fetch("/api/printers/slicers");
        if (!res.ok) return;
        const data = await res.json();
        // Through a tunnel or proxy the server sees a local client, so the address bar has to agree
        const isBrowserOnLoopback = ["localhost", "127.0.0.1", "::1", "[::1]"].includes(location.hostname);
        slicerClientIsLocal = Boolean(data.client_is_local) && isBrowserOnLoopback;
        detectedLocalSlicers = Array.isArray(data.slicers) ? data.slicers : [];
        if (Array.isArray(data.deep_link_slicers)) remoteDeepLinkSlicers = data.deep_link_slicers;

        const { badge, options } = slicerChoices(slicerClientIsLocal, detectedLocalSlicers, remoteDeepLinkSlicers);
        const badgeEl = document.getElementById("printModalSlicerBadge");
        badgeEl.className = `badge ${badge.cls}`;
        badgeEl.textContent = badge.text;
        const sel = document.getElementById("modalSlicerSelect");
        const chosen = sel.value;
        sel.replaceChildren(...options.map(o => new Option(o.label, o.value)));
        if (options.some(o => o.value === chosen)) sel.value = chosen;
        syncRemoteSlicerHint();
        renderAllPrintKits(); // the plates may have been listed before this answer arrived
      } catch (_) {}
    }

    function syncRemoteSlicerHint() {
      document.getElementById("printModalRemoteHint").classList.toggle("show", !slicerClientIsLocal || Boolean(lastDeepLinkDownload));
      document.getElementById("printModalRemoteHintText").textContent =
        `${slicerClientIsLocal ? "" : `Studio is running on ${location.host}. `}Open in Bambu Studio hands a 2-minute signed link to Bambu Studio on this computer. `
        + "If Bambu Studio blocks Studio's self-signed HTTPS certificate, use Download .3mf beside any plate.";
      const link = document.getElementById("printModalRemoteFallback");
      link.style.display = lastDeepLinkDownload ? "inline-flex" : "none";
      if (lastDeepLinkDownload) {
        link.href = lastDeepLinkDownload.url;
        link.download = lastDeepLinkDownload.filename;
        link.textContent = `⬇ Download ${lastDeepLinkDownload.filename}`;
      }
    }

    /**
     * Link that makes Bambu Studio on this computer download and open a plate.
     * Bambu Studio cuts the link at the literal "&name=", so that must come last and the URL before it needs a "?".
     */
    function buildBambuStudioDeepLink(signedRelativeUrl, filename, platformHint) {
      if (typeof signedRelativeUrl !== "string" || !signedRelativeUrl.startsWith("/") || signedRelativeUrl.startsWith("//")) {
        throw new Error("The plate link must be a path on this Studio server.");
      }
      if (typeof filename !== "string" || !/^[A-Za-z0-9._-]+\.3mf$/i.test(filename)) {
        throw new Error("The plate must have a plain .3mf file name.");
      }
      const url = new URL(signedRelativeUrl, window.location.origin);
      if (url.origin !== window.location.origin) { // browsers read "/\" like "//"
        throw new Error("The plate link must be a path on this Studio server.");
      }
      const absUrl = url.toString();
      const payload = absUrl.includes("?") ? `${absUrl}&name=${filename}` : `${absUrl}?dl=1&name=${filename}`;
      const isMac = /(Mac|Macintosh)/i.test(platformHint ?? (navigator.platform || navigator.userAgent || ""));
      return isMac
        ? `bambustudioopen://${encodeURIComponent(payload)}`
        : `bambustudio://open?file=${encodeURIComponent(payload)}`;
    }

    /** Finish an open-in-slicer request: follow the link, confirm the launch, or download the plate. */
    function launchSlicerResponse(data, fallbackDownloadUrl) {
      const downloadUrl = data.download_url || fallbackDownloadUrl;
      if (data.launch_mode === "deep_link" && data.signed_download_url && data.filename) {
        try {
          clickHiddenLink(buildBambuStudioDeepLink(data.signed_download_url, data.filename));
          lastDeepLinkDownload = { url: downloadUrl, filename: data.filename };
          syncRemoteSlicerHint();
          showToast(
            "Opening in Bambu Studio…",
            "Allow the prompt to open Bambu Studio. If nothing opens, or it blocks Studio's self-signed HTTPS certificate, click Download .3mf instead.",
            "info", 7000
          );
          return;
        } catch (err) {
          console.warn("Could not build the Bambu Studio link, downloading instead:", err);
        }
      }
      if (data.launched) {
        showToast(`Opened in ${data.slicer}`, data.message || "", "ok");
        return;
      }
      triggerDownload(downloadUrl, data.filename);
      showToast(`Downloaded ${data.filename || "plate.3mf"}`, "Open it in Bambu Studio to slice and print.", "ok");
    }

    /** The first choice of the slicer menu, for the places that have no menu of their own. */
    const defaultSlicerId = () => slicerChoices(slicerClientIsLocal, detectedLocalSlicers, remoteDeepLinkSlicers).options[0].value;

    /** Open a .3mf plate in a slicer here, through a link, or as a download. */
    async function openInSlicer({ url, body, fallbackDownloadUrl, btnEl, slicer }) {
      slicer ||= defaultSlicerId();
      if (slicer === "download") {
        launchSlicerResponse({}, fallbackDownloadUrl);
        return;
      }
      await withButtonBusy(btnEl, "Opening…", async () => {
        try {
          const res = await fetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ...body, slicer, launch_mode: slicerClientIsLocal ? "auto" : "deep_link" }),
          });
          const data = await res.json().catch(() => ({}));
          if (res.ok) {
            launchSlicerResponse(data, fallbackDownloadUrl);
          } else if (res.status === 403) {
            triggerDownload(fallbackDownloadUrl);
            showToast(
              "Downloaded the plate instead",
              "Opening plates from another computer needs ORBITSCAN_API_TOKEN on the Studio computer. Open the file in Bambu Studio to slice and print.",
              "warn", 7000
            );
          } else {
            showToast("Could not open the plate", `${data.detail || `HTTP ${res.status}`} — try Download .3mf instead.`, "error");
          }
        } catch (err) {
          showToast("Could not open the plate", String(err?.message || err), "error");
        }
      });
    }

    let useMulticolorPlatter = false;
    try {
      useMulticolorPlatter = localStorage.getItem("orbitscan_multicolor_platter") === "1";
    } catch (_) {}

    function syncMulticolorPlatterToggleUI() {
      const toggles = [
        document.getElementById("modalMulticolorPlatterToggle"),
        document.getElementById("connMulticolorPlatterToggle"),
      ];
      toggles.forEach((cb) => { if (cb) cb.checked = useMulticolorPlatter; });
      const hints = [
        document.getElementById("modalMulticolorPlatterHint"),
        document.getElementById("connMulticolorPlatterHint"),
      ];
      const hintText = useMulticolorPlatter
        ? "On: Single-color platters & XL rim wedges are removed from the plates below and replaced with pre-colored Matte White + Matte Black ArUco .3mf plates — zero duplicate parts."
        : "Off: Single-color platters & XL rim wedges stay in the plates below (pair with paper ArUco PDF mat).";
      hints.forEach((el) => { if (el) el.textContent = hintText; });
      const badges = [
        document.getElementById("modalMulticolorPlatterBadge"),
        document.getElementById("connMulticolorPlatterBadge"),
      ];
      badges.forEach((b) => {
        if (!b) return;
        b.className = useMulticolorPlatter ? "badge b-pass" : "badge b-muted";
        b.textContent = useMulticolorPlatter ? "2-Color Pre-Set ✓" : "Single-Color";
      });
    }

    function setMulticolorPlatterEnabled(enabled) {
      useMulticolorPlatter = Boolean(enabled);
      try { localStorage.setItem("orbitscan_multicolor_platter", useMulticolorPlatter ? "1" : "0"); } catch (_) {}
      syncMulticolorPlatterToggleUI();
      fetchPrintKits();
    }

    ["modalMulticolorPlatterToggle", "connMulticolorPlatterToggle"].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", (e) => setMulticolorPlatterEnabled(e.target.checked));
    });
    syncMulticolorPlatterToggleUI();

    const selectedBedArgs = () => activePrinterId === "custom"
      ? { bed_x_mm: customPrinterVol[0], bed_y_mm: customPrinterVol[1], bed_z_mm: customPrinterVol[2] }
      : activePrinterId ? { printer_id: activePrinterId } : {};

    function printKitQuery() {
      const params = new URLSearchParams(selectedBedArgs());
      if (useMulticolorPlatter) params.set("multicolor_platter", "true");
      return params.toString();
    }

    const platePath = (variantId, plateNum, query) =>
      `/api/printers/kits/${encodeURIComponent(variantId)}/plate/${plateNum}.3mf?${query}`;

    function openPlateInSlicer(variantId, plateNum, btnEl, slicer) {
      return openInSlicer({
        url: `/api/printers/kits/${encodeURIComponent(variantId)}/open-in-slicer`,
        body: { plate: plateNum, multicolor_platter: useMulticolorPlatter, ...selectedBedArgs() },
        fallbackDownloadUrl: platePath(variantId, plateNum, printKitQuery()),
        btnEl,
        slicer,
      });
    }

    async function fetchPrintKits() {
      const listEls = [document.getElementById("printKitsList"), document.getElementById("printModalKitsList")].filter(Boolean);
      const badgeEl = document.getElementById("printKitsPrinterBadge");
      if (listEls.length === 0) return;
      const seq = ++_printKitsReqSeq;
      try {
        const query = printKitQuery();
        const res = await fetch(`/api/printers/kits?${query}`);
        if (seq !== _printKitsReqSeq) return;
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (seq !== _printKitsReqSeq) return;
        lastPrintKitsResponse = data;
        lastPrintKitsQuery = query;
        const pr = data.printer || {};
        const bv = Array.isArray(pr.build_volume_mm) ? pr.build_volume_mm : [220, 220, 220];
        if (badgeEl) {
          badgeEl.textContent = `${Math.round(bv[0])}×${Math.round(bv[1])} mm`;
        }
        renderAllPrintKits();
      } catch (err) {
        if (seq === _printKitsReqSeq) {
          listEls.forEach(el => { el.textContent = "Could not load print kits."; });
        }
      }
    }

    function renderAllPrintKits() {
      if (!lastPrintKitsResponse) return;
      const kits = lastPrintKitsResponse.kits || [];
      renderPrintKits(document.getElementById("printKitsList"), kits, lastPrintKitsQuery, "all");
      renderPrintKits(document.getElementById("printModalKitsList"), kits, lastPrintKitsQuery, activePrintKitFilter);
    }

    const plateCountText = (n) => `${n} ${n === 1 ? "plate" : "plates"}`;

    // "02b_xl_platter_rim_wedge_x8.stl" -> "02b platter rim wedge"
    const kitPartName = (filename) => String(filename).replace(/\.stl$/i, "").replace(/_x\d+$/, "").replace("_zero_hw", "").replace("_xl_", "_").replace(/_/g, " ");

    function printerTooSmallBanner(tooBig, total) {
      const printer = lastPrintKitsResponse?.printer || {};
      const [bedX, bedY] = (printer.build_volume_mm || []).map(Math.round);
      const name = printer.name || "The selected printer";
      const banner = document.createElement("div");
      banner.className = "fit-banner fit-warn";
      banner.setAttribute("role", "status");
      const title = document.createElement("strong");
      title.textContent = tooBig === total ? `${name} is too small for ${total === 1 ? "this kit" : "these kits"}`
        : `${tooBig} of these ${total} kits ${tooBig === 1 ? "does" : "do"} not fit ${name}`;
      const text = document.createElement("span");
      text.textContent = `${bedX && bedY ? `Its bed is ${bedX} × ${bedY} mm, and ` : "Its bed is too small: "}`
        + "at least one part of each kit that does not fit is larger, so there are no plates to print. "
        + "Choose a printer with a bed of 220 × 220 mm or more. You can also scan without a rig, holding the iPhone.";
      banner.append(title, text);
      return banner;
    }

    function renderPrintKits(container, kits, queryStr, filter = "all") {
      container.textContent = "";
      const inPrintDialog = container.id === "printModalKitsList"; // the only list with a slicer menu
      const filteredKits = Array.isArray(kits) ? kits.filter(k => kitMatchesFilter(k.id, filter)) : [];
      if (filteredKits.length === 0) {
        const empty = document.createElement("div");
        empty.style.cssText = "font-size:11.5px;color:var(--muted);";
        empty.textContent = "No print kits match this hardware filter.";
        container.appendChild(empty);
        return;
      }
      const tooBig = filteredKits.filter(k => !k.fits_printer).length;
      if (tooBig) container.appendChild(printerTooSmallBanner(tooBig, filteredKits.length));
      const installedSlicer = slicerClientIsLocal ? detectedLocalSlicers.find(s => s.installed) : null;
      const openLabel = installedSlicer ? `Open in ${installedSlicer.name}` : "Open in Bambu Studio";
      filteredKits.forEach((kit) => {
        const card = document.createElement("div");
        card.style.cssText = "border:1px solid var(--border);border-radius:10px;padding:10px 11px;background:rgba(15,23,42,0.55);display:flex;flex-direction:column;gap:7px;";

        const topRow = document.createElement("div");
        topRow.style.cssText = "display:flex;justify-content:space-between;align-items:flex-start;gap:8px;flex-wrap:wrap;";

        const titleWrap = document.createElement("div");
        titleWrap.style.cssText = "display:flex;flex-direction:column;gap:2px;min-width:0;flex:1;";

        const titleLine = document.createElement("div");
        titleLine.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";

        const titleSpan = document.createElement("strong");
        titleSpan.style.fontSize = "12.5px";
        titleSpan.textContent = kit.short_name || kit.name;
        titleLine.appendChild(titleSpan);

        const statusBadge = document.createElement("span");
        statusBadge.className = kit.hardware_status === "ready" ? "badge b-pass" : "badge b-warn";
        statusBadge.textContent = { ready: "Ready", simulated: "Simulated · Not yet built" }[kit.hardware_status] || "WIP · Untested";
        titleLine.appendChild(statusBadge);
        if (kit.upgrade_from) {
          const addOn = document.createElement("span");
          addOn.className = "badge b-a";
          addOn.textContent = "Add-on · Needs the manual kit";
          titleLine.appendChild(addOn);
        }
        if (kit.multicolor_platter) {
          const mcTag = document.createElement("span");
          mcTag.className = "badge b-pass";
          mcTag.textContent = "Built-In Multi-Color ArUco Platter ✓";
          titleLine.appendChild(mcTag);
        }
        titleWrap.appendChild(titleLine);

        const metaLine = document.createElement("div");
        metaLine.style.cssText = "font-size:11px;color:var(--muted);";
        if (kit.fits_printer) {
          metaLine.textContent = `${kit.total_pieces} pieces on ${plateCountText(kit.plate_count)} · ${Math.round(kit.total_est_pla_grams)} g (~$${kit.est_filament_cost_usd})`;
        } else {
          metaLine.style.color = "#fbbf24";
          metaLine.textContent = kit.fit_error || "Exceeds selected printer bed size";
        }
        titleWrap.appendChild(metaLine);
        topRow.appendChild(titleWrap);

        const actionsWrap = document.createElement("div");
        actionsWrap.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";

        const guideBtn = document.createElement("button");
        guideBtn.type = "button";
        guideBtn.className = "sm ghost";
        guideBtn.setAttribute("data-testid", "kit-open-guide-btn");
        guideBtn.setAttribute("aria-label", `Open print guide for ${kit.short_name || kit.name}`);
        guideBtn.textContent = "📖 Open Guide";
        guideBtn.addEventListener("click", () => {
          if (typeof guidesHub !== "undefined" && guidesHub) {
            guidesHub.open({ category: "print_kits", kitId: kit.id });
          }
        });
        actionsWrap.appendChild(guideBtn);

        if (kit.fits_printer) {
          const dlLink = document.createElement("a");
          dlLink.className = "link-btn primary";
          dlLink.href = `/api/printers/kits/${encodeURIComponent(kit.id)}/download?${queryStr}`;
          dlLink.style.cssText = "text-decoration:none;white-space:nowrap;flex:0 0 auto;padding:5px 10px;border-radius:8px;font-size:11.5px;font-weight:700;background:linear-gradient(135deg,#0369a1,#1d4ed8);border:none;color:#fff;";
          dlLink.textContent = `⬇ Download whole kit (${plateCountText(kit.plate_count)}, .zip)`;
          actionsWrap.appendChild(dlLink);
        }
        topRow.appendChild(actionsWrap);
        card.appendChild(topRow);

        if (kit.summary) {
          const summaryEl = document.createElement("div");
          summaryEl.style.cssText = "font-size:11.5px;color:#cbd5e1;line-height:1.4;";
          summaryEl.textContent = kit.summary;
          card.appendChild(summaryEl);
        }
        if (kit.slicer_notes) {
          const notesEl = document.createElement("div");
          notesEl.style.cssText = "font-size:11px;color:var(--muted);line-height:1.38;padding:5px 8px;border-radius:7px;background:rgba(10,16,27,0.55);border:1px solid var(--border);";
          notesEl.innerHTML = `<b style="color:var(--cyan);">Slicer:</b> ${escHtml(kit.slicer_notes)}`;
          card.appendChild(notesEl);
        }

        if (kit.fits_printer && Array.isArray(kit.plates) && kit.plates.length > 0) {
          const details = document.createElement("details");
          details.style.cssText = "font-size:11px;color:var(--muted);";
          const sum = document.createElement("summary");
          sum.style.cssText = "cursor:pointer;user-select:none;";
          details.open = inPrintDialog;
          sum.textContent = kit.plates.length > 1 ? `What is on each plate (print all ${kit.plates.length})` : "What is on the plate";
          details.appendChild(sum);

          const rows = document.createElement("div");
          rows.style.cssText = "display:flex;flex-direction:column;gap:5px;margin-top:6px;";
          kit.plates.forEach((pl) => {
            const isMc = Boolean(pl.multicolor);
            const row = document.createElement("div");
            row.style.cssText = isMc
              ? "display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 8px;border-radius:7px;border:1px solid rgba(16,185,129,0.45);background:rgba(16,185,129,0.09);"
              : "display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 8px;border-radius:7px;border:1px solid var(--border);background:rgba(30,41,59,0.6);";

            const text = document.createElement("div");
            text.style.cssText = "flex:1 1 200px;min-width:0;line-height:1.4;";
            const headWrap = document.createElement("div");
            headWrap.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
            const head = document.createElement("strong");
            head.style.color = "var(--text)";
            head.textContent = `Plate ${pl.plate} of ${kit.plates.length} · ${pl.piece_count} ${pl.piece_count === 1 ? "piece" : "pieces"} · ${Math.round(pl.est_pla_grams)} g`;
            headWrap.appendChild(head);
            if (isMc) {
              const mcBadge = document.createElement("span");
              mcBadge.className = "badge b-pass";
              mcBadge.textContent = pl.multicolor_badge || "2-Color · Pre-Set";
              headWrap.appendChild(mcBadge);
            }
            text.appendChild(headWrap);
            const names = document.createElement("div");
            names.textContent = (pl.parts || [])
              .map(pt => isMc ? String(pt.filename) : `${kitPartName(pt.filename)}${pt.qty_on_plate > 1 ? ` ×${pt.qty_on_plate}` : ""}`)
              .join(", ");
            text.appendChild(names);
            row.appendChild(text);

            const a = document.createElement("a");
            a.href = platePath(kit.id, pl.plate, queryStr);
            a.style.cssText = "color:var(--cyan);font-weight:600;white-space:nowrap;";
            a.textContent = "Download .3mf";
            a.setAttribute("aria-label", `Download plate ${pl.plate} of ${kit.short_name}`);
            row.appendChild(a);

            const launchBtn = document.createElement("button");
            launchBtn.type = "button";
            launchBtn.className = isMc ? "sm primary" : "sm ghost";
            launchBtn.style.cssText = "white-space:nowrap;font-size:11px;padding:4px 8px;";
            launchBtn.textContent = openLabel;
            launchBtn.setAttribute("aria-label", `${openLabel}: plate ${pl.plate} of ${kit.short_name}`);
            launchBtn.addEventListener("click", () => openPlateInSlicer(
              kit.id, pl.plate, launchBtn, inPrintDialog ? document.getElementById("modalSlicerSelect").value : undefined
            ));
            row.appendChild(launchBtn);
            rows.appendChild(row);
          });
          details.appendChild(rows);
          card.appendChild(details);
        }

        container.appendChild(card);
      });
    }

    function openPrintScannerModal(initialFilter = "all") {
      setPrintKitFilter(initialFilter);
      openModal(printScannerModal, closePrintScannerModal);
      printScannerModal.querySelector(".alerts-body").scrollTop = 0;
      fetchLocalSlicers().then(() => fetchPrintKits());
    }
    function closePrintScannerModal() {
      closeModal(printScannerModal);
      lastDeepLinkDownload = null;
      syncRemoteSlicerHint();
    }
    document.getElementById("btnOpenPrintScanner")?.addEventListener("click", () => openPrintScannerModal());
    document.getElementById("btnSidebarPrintScanner")?.addEventListener("click", () => openPrintScannerModal());
    document.getElementById("btnOnboardPrintScanner")?.addEventListener("click", () => {
      const hwToFilter = { handheld: "all", manual: "manual", compact: "compact", xl_450: "xl" };
      openPrintScannerModal(hwToFilter[onboardingHwChoice]);
    });
    document.getElementById("btnClosePrintScanner")?.addEventListener("click", closePrintScannerModal);
    document.getElementById("printScannerModal")?.addEventListener("click", (e) => {
      if (e.target === e.currentTarget) closePrintScannerModal();
    });
    document.getElementById("modalPrintKitPrinterSelect")?.addEventListener("change", (e) => {
      activePrinterId = e.target.value;
      syncPrinterUI();
      checkPrinterFitForActivePart();
    });
    fetchLocalSlicers();

    /** The CAD viewport shows the fit only while it has a model. */
    function paintFitHuds() {
      [["viewerFitHud", true], ["cadViewerFitHud", cadViewport.hasMesh()]].forEach(([id, hasModel]) => {
        const hud = document.getElementById(id);
        hud.style.display = lastFitHud && hasModel ? "inline" : "none";
        hud.style.color = lastFitHud?.color || "";
        hud.textContent = lastFitHud?.text || "";
      });
    }

    function renderPrinterFit(fit) {
      const box = document.getElementById("metPrinterFitBox");
      const badge = document.getElementById("metPrinterFitBadge");
      const detail = document.getElementById("metPrinterFitDetail");
      if (!fit || !box) return;

      const bv = Array.isArray(fit.build_volume_mm) ? fit.build_volume_mm.join("×") : "";
      const pname = fit.printer_name || fit.printer_id || "Target Printer";
      box.style.display = "flex";
      if (fit.fits_flat) {
        box.className = "fit-banner fit-ok";
        badge.textContent = `✓ Fits ${pname} (${bv} mm)`;
        detail.textContent = fit.recommendation || `Fits flat on bed with ${fit.margin_mm ?? 0} mm margin.`;
        lastFitHud = { color: "#34d399", text: `✓ Fits ${pname}` };
      } else if (fit.fits_diagonal) {
        box.className = "fit-banner fit-diag";
        badge.textContent = `✓ Fits diagonally (${fit.recommended_rotation_deg || 45}°) on ${pname}`;
        detail.textContent = fit.recommendation || `Rotate ${fit.recommended_rotation_deg || 45}° on XY bed (${bv} mm).`;
        lastFitHud = { color: "#22d3ee", text: `✓ Fits ${fit.recommended_rotation_deg || 45}° diag` };
      } else {
        box.className = "fit-banner fit-diag";
        const maxAxis = Array.isArray(fit.dimensions_mm) ? Math.round(Math.max(...fit.dimensions_mm)) : "";
        badge.textContent = `✂ Multi-part print (${maxAxis ? `${maxAxis} mm ` : ""}exceeds ${pname} bed — split in slicer or scale down)`;
        detail.textContent = fit.recommendation || `Exceeds ${bv} mm build volume by ${fit.overflow_mm ?? 0} mm — can be split into pieces or scaled down.`;
        lastFitHud = { color: "#22d3ee", text: `✂ Split to print (${pname})` };
      }
      paintFitHuds();
    }

    async function checkPrinterFitForActivePart() {
      if (!lastMetrologyDims) return;
      const dims = Array.isArray(lastMetrologyDims)
        ? lastMetrologyDims
        : [Number(lastMetrologyDims.x), Number(lastMetrologyDims.y), Number(lastMetrologyDims.z)];
      if (dims.some(n => !Number.isFinite(n) || n <= 0)) return;
      try {
        const body = { dimensions_mm: dims, printer_id: activePrinterId };
        if (activePrinterId === "custom") body.custom_volume_mm = customPrinterVol;
        const res = await fetch("/api/printers/check-fit", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (!res.ok) return;
        renderPrinterFit(await res.json());
      } catch (_) {}
    }

    async function fetchPrinters() {
      try {
        const res = await fetch("/api/printers");
        if (!res.ok) return;
        const data = await res.json();
        printersCatalog = Array.isArray(data.printers) ? data.printers : [];
        defaultPrinterId = data.default_printer_id || "bambu_h2d_h2c";
        if (!printersCatalog.some(p => p.id === activePrinterId)) {
          activePrinterId = defaultPrinterId;
        }
        if (Array.isArray(data.custom_volume_mm) && data.custom_volume_mm.length === 3) {
          customPrinterVol = data.custom_volume_mm.map(Number);
          ["customBedX", "connCustomBedX"].forEach(id => { const el = document.getElementById(id); if (el) el.value = String(customPrinterVol[0]); });
          ["customBedY", "connCustomBedY"].forEach(id => { const el = document.getElementById(id); if (el) el.value = String(customPrinterVol[1]); });
          ["customBedZ", "connCustomBedZ"].forEach(id => { const el = document.getElementById(id); if (el) el.value = String(customPrinterVol[2]); });
        }
        populatePrinterSelects();
        syncPrinterUI();
        if (lastMetrologyDims) checkPrinterFitForActivePart();
      } catch (err) {
        console.warn("Could not load printer profiles:", err);
      }
    }

    async function saveDefaultPrinter(triggerBtn, fromConn = false) {
      return withButtonBusy(triggerBtn, "Saving…", async () => {
        const payload = { printer_id: activePrinterId };
        if (activePrinterId === "custom") payload.custom_volume_mm = readCustomVolume(fromConn);
        const res = await fetch("/api/printers/default", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Could not save default printer", err.detail || res.statusText, "error");
          return;
        }
        const data = await res.json();
        printersCatalog = Array.isArray(data.printers) ? data.printers : printersCatalog;
        defaultPrinterId = data.default_printer_id || activePrinterId;
        activePrinterId = defaultPrinterId;
        populatePrinterSelects();
        syncPrinterUI();
        if (lastMetrologyDims) checkPrinterFitForActivePart();
        const p = getActivePrinterObj();
        showToast("Default printer saved", `${p?.name || defaultPrinterId} persisted for future scans.`, "ok");
      });
    }

    document.getElementById("printerSelect").addEventListener("change", (e) => {
      activePrinterId = e.target.value;
      syncPrinterUI();
      checkPrinterFitForActivePart();
      onCadBriefFormChanged();
    });
    document.getElementById("connPrinterSelect").addEventListener("change", (e) => {
      activePrinterId = e.target.value;
      syncPrinterUI();
      checkPrinterFitForActivePart();
      onCadBriefFormChanged();
    });
    ["customBedX", "customBedY", "customBedZ"].forEach(id => {
      document.getElementById(id).addEventListener("change", () => {
        readCustomVolume(false);
        syncPrinterUI();
        checkPrinterFitForActivePart();
      });
    });
    ["connCustomBedX", "connCustomBedY", "connCustomBedZ"].forEach(id => {
      document.getElementById(id).addEventListener("change", () => {
        readCustomVolume(true);
        syncPrinterUI();
        checkPrinterFitForActivePart();
      });
    });
    document.getElementById("btnSetDefaultPrinter").addEventListener("click", (e) => saveDefaultPrinter(e.currentTarget, false));
    document.getElementById("btnConnSetDefaultPrinter").addEventListener("click", (e) => saveDefaultPrinter(e.currentTarget, true));
    document.getElementById("headerPrinterPill").addEventListener("click", () => {
      openConnectionsModal();
      fetchRigStatusOnce();
      document.getElementById("connPrinterSection")?.scrollIntoView({ behavior: "smooth", block: "center" });
    });

    async function triggerTestRigButton(btn) {
      return withButtonBusy(btn, "Triggering…", async () => {
        const res = await fetch("/api/rig/simulate-button", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: autoScanRunning ? "abort_scan" : "start_scan", press_ms: autoScanRunning ? 1600 : 180 }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Test button failed", err.detail || res.statusText, "error");
          return;
        }
        const out = await res.json();
        if (out.event) handleRigButtonEvent(out.event, { fromDirectClick: true });
      });
    }
    document.getElementById("btnTestRigButtonHero").addEventListener("click", (e) => triggerTestRigButton(e.currentTarget));
    document.getElementById("btnRigTestBtnSide").addEventListener("click", (e) => triggerTestRigButton(e.currentTarget));
    document.getElementById("btnConnTestButton").addEventListener("click", (e) => triggerTestRigButton(e.currentTarget));

    function handleRigButtonEvent(ev, { silentPrime = false, fromDirectClick = false } = {}) {
      if (!ev || !ev.event_id) return;
      if (seenButtonEventIds.has(ev.event_id)) return;
      seenButtonEventIds.add(ev.event_id);
      if (seenButtonEventIds.size > 100) {
        const first = seenButtonEventIds.values().next().value;
        seenButtonEventIds.delete(first);
      }
      if (silentPrime) return;

      const srcLabel = ev.source === "simulated" ? "Simulated Rig Button" : "Physical Lazy Susan Button";
      if (ev.action === "abort_scan") {
        playButtonChime(true);
        showToast(`${srcLabel}: Long-Press Abort`, "Stopping the scan. The table and the arm stay where they are.", "warn", 5000);
        stopMotorizedAutoScan();
      } else if (ev.action === "start_scan") {
        const starting = ev.scan_plan && !isManualArmMode() && !lastRigSnapshot?.is_simulated
          ? `Taking ${ev.photos} photos, as set on the rig.`
          : "Launching automated 360° multi-angle scan…";
        if (ev.source === "simulated" && !fromDirectClick && document.hidden) {
          return;
        }
        if (ev.source !== "simulated" && document.hidden) {
          setTimeout(() => {
            if (autoScanRunning || autoScanStartInFlight || lastAutoScanStatus === "waiting_for_arm") return;
            playButtonChime(false);
            showToast(`${srcLabel} Pressed!`, starting, "ok", 5000);
            if (activeTab !== "scan") switchTab("scan");
            startMotorizedAutoScan(true, ev.scan_plan);
          }, 180);
          return;
        }
        playButtonChime(false);
        if (ev.handled_by_server === true) {
          const isFullStart = ev.handled_action === "start_scan";
          showToast(
            `${srcLabel} Pressed!`,
            isFullStart ? "Launching Zero-Touch automated 360° scan…" : "Starting next 360° ring…",
            "ok",
            4500,
          );
          if (activeTab !== "scan") switchTab("scan");
          return;
        }
        if (lastAutoScanStatus === "waiting_for_arm") {
          showToast(`${srcLabel} Pressed!`, "Starting next 360° ring…", "ok", 4500);
          if (activeTab !== "scan") switchTab("scan");
          startNextManualArmRing();
          return;
        }
        showToast(`${srcLabel} Pressed!`, starting, "ok", 5000);
        if (activeTab !== "scan") switchTab("scan");
        startMotorizedAutoScan(true, ev.scan_plan);
      }
    }

    async function fetchRigStatusOnce() {
      try {
        const res = await fetch("/api/rig/status");
        if (!res.ok) return;
        const st = await res.json();
        renderRigState(st, null);
        if (st.last_button_event) {
          handleRigButtonEvent(st.last_button_event, { silentPrime: !buttonListenerPrimed });
        }
        buttonListenerPrimed = true;
      } catch (_) {}
    }

    function startRigFallbackPolling() {
      if (rigFallbackPollTimer) return;
      rigFallbackPollTimer = setInterval(fetchRigStatusOnce, 3500);
    }
    function stopRigFallbackPolling() {
      if (rigFallbackPollTimer) { clearInterval(rigFallbackPollTimer); rigFallbackPollTimer = null; }
    }

    function connectRigEventsSSE() {
      if (rigSseReconnectTimer) { clearTimeout(rigSseReconnectTimer); rigSseReconnectTimer = null; }
      if (rigEventSource) { try { rigEventSource.close(); } catch (_) {} rigEventSource = null; }
      const sseBadge = document.getElementById("connSseBadge");
      if (typeof EventSource === "undefined") {
        if (sseBadge) { sseBadge.className = "badge b-warn"; sseBadge.textContent = "Polling Fallback"; }
        startRigFallbackPolling();
        return;
      }
      const es = new EventSource("/api/rig/events");
      rigEventSource = es;

      es.onopen = () => {
        if (rigEventSource !== es) return;
        stopRigFallbackPolling();
        if (sseBadge) { sseBadge.className = "badge b-pass"; sseBadge.textContent = "SSE Live ✓"; }
      };
      es.addEventListener("rig_status", (e) => {
        try {
          const st = JSON.parse(e.data);
          renderRigState(st, null);
          if (st.last_button_event && !buttonListenerPrimed) {
            handleRigButtonEvent(st.last_button_event, { silentPrime: true });
          }
          buttonListenerPrimed = true;
        } catch (_) {}
      });
      es.addEventListener("rig_button", (e) => {
        try {
          const ev = JSON.parse(e.data);
          buttonListenerPrimed = true;
          handleRigButtonEvent(ev, { silentPrime: false });
        } catch (_) {}
      });
      es.addEventListener("rig_stop_failed", (e) => {
        try {
          const ev = JSON.parse(e.data);
          showRigStopFailedAlert(ev.error || ev.message || "Rig did not confirm emergency stop.");
        } catch (_) {}
      });
      es.addEventListener("rig_stop_recovered", (e) => {
        try {
          const ev = JSON.parse(e.data);
          hideRigStopFailedAlert();
          showToast("Rig Stop Confirmed ✓", ev.message || "Rig halted safely.", "ok", 4500);
        } catch (_) {}
      });
      es.onerror = () => {
        if (rigEventSource !== es) return;
        try { es.close(); } catch (_) {}
        rigEventSource = null;
        if (sseBadge) { sseBadge.className = "badge b-warn"; sseBadge.textContent = "Reconnecting…"; }
        const navDot = document.getElementById("navRigDot");
        if (lastRigSnapshot?.connected && navDot) navDot.className = "svc-dot warn";
        startRigFallbackPolling();
        rigSseReconnectTimer = setTimeout(connectRigEventsSSE, 4000);
      };
    }

    // -----------------------------------------------------------------------
    // 3-STEP GUIDED ONBOARDING WIZARD (CONNECT IPHONE LAST)
    // -----------------------------------------------------------------------
    // -----------------------------------------------------------------------
    // AI MODEL PICKER: future-proof labels + live per-provider model discovery
    // -----------------------------------------------------------------------
    const MODEL_SURFACES = {
      cad: {
        provider: "cadAiProvider", input: "cadAiModel", list: "cadAiModelList", chips: "cadModelQuickChips",
        status: "cadLocalDiscoveryStatus", key: "cadAiApiKey", baseUrl: "cadAiBaseUrl", refresh: "btnDetectLocalModels",
        menu: "cadAiModelMenu", toggle: "btnCadModelMenu",
      },
      onboard: {
        provider: "onboardAiProvider", input: "onboardAiModel", list: "onboardAiModelList", chips: "onboardModelQuickChips",
        status: "onboardModelDiscoveryStatus", key: "onboardAiApiKey", baseUrl: "", refresh: "btnOnboardRefreshModels",
        menu: "onboardAiModelMenu", toggle: "btnOnboardModelMenu",
      },
      // The Stage 2 field shows the same provider and draft as the settings form
      stage: {
        provider: "cadAiProvider", input: "s3AiModelInput", list: "", chips: "", status: "",
        key: "cadAiApiKey", baseUrl: "cadAiBaseUrl", refresh: "btnS3RefreshModels",
        menu: "s3AiModelMenu", toggle: "btnS3ModelMenu",
      },
    };
    // Keyed by provider for the saved config, or "provider::baseUrl" for unsaved drafts:
    // { items, live, cached, fetchedAt, note, warning, needsApiKey }
    const modelSurfaceSeq = { cad: 0, onboard: 0 };
    const modelSurfaceLoading = { cad: "", onboard: "" };

    function providerMeta(provId) {
      return (cadAgentStatus?.providers || []).find(p => p.id === provId) || null;
    }

    function providerSupportsDiscovery(provId) {
      const meta = providerMeta(provId);
      if (meta && typeof meta.supports_live_discovery === "boolean") return meta.supports_live_discovery;
      return Boolean(provId) && provId !== "external_agent";
    }

    /** The key typed into a picker's form, only for cloud providers (never a hidden field's leftover). */
    function typedCloudKey(surface, provId) {
      if (!CLOUD_PROVIDERS.has(provId)) return "";
      return (document.getElementById(MODEL_SURFACES[surface].key)?.value || "").trim();
    }


    /** Forget an unsaved key so it can never go to another provider or host. */
    function clearTypedKey(surface) {
      const el = document.getElementById(MODEL_SURFACES[surface].key);
      if (!el) return;
      el.value = "";
      delete el.dataset.origin;
    }

    /** Remember which host a typed key was meant for (Tab 2 has an editable endpoint). */
    function noteKeyOrigin() {
      const keyEl = document.getElementById("cadAiApiKey");
      if (keyEl) keyEl.dataset.origin = urlOrigin(document.getElementById("cadAiBaseUrl")?.value);
    }

    /** Clear the Tab 2 key when the endpoint now points at a different host. Returns true if cleared. */
    function guardKeyForBaseUrl() {
      const keyEl = document.getElementById("cadAiApiKey");
      if (!keyEl?.value) return false;
      if (urlOrigin(document.getElementById("cadAiBaseUrl")?.value) === keyEl.dataset.origin) return false;
      clearTypedKey("cad");
      return true;
    }

    /** Drop any in-flight load for a picker so its "Fetching…" line cannot stick. */
    function resetModelSurfaceLoad(surface) {
      modelSurfaceSeq[surface]++;
      modelSurfaceLoading[surface] = "";
    }

    /** True when a cloud provider has neither a saved key nor a typed one, so a live fetch would fail. */
    function providerNeedsKey(provId, typedKey) {
      if (String(typedKey || "").trim()) return false;
      const meta = providerMeta(provId);
      const needsKey = meta && typeof meta.requires_api_key === "boolean" ? meta.requires_api_key : CLOUD_PROVIDERS.has(provId);
      if (!needsKey) return false;
      const cfg = cadAgentStatus?.config || {};
      const extReady = extensionsStudioAgent?.available_providers?.find(p => p && p.id === provId)?.ready === true;
      return !(Boolean(meta?.api_key_configured) || (cfg.ai_provider === provId && cfg.api_key_configured) || extReady);
    }

    function providerSourceName(provId) {
      return PROVIDER_MODEL_SOURCES[provId] || providerMeta(provId)?.name || provId;
    }

    /** Cache slot: the provider itself for the saved config, a separate slot for an unsaved key or endpoint. */
    function modelCacheKey(provId, { apiKey = "", baseUrl = "" } = {}) {
      return apiKey || baseUrl ? `${provId}::${baseUrl}` : provId;
    }

    /** The cached list to show: an unsaved draft's own list when it has one, else the saved config's. */
    function modelEntryFor(provId, cacheKey = provId) {
      return (cacheKey !== provId && providerModelsCache[cacheKey]) || providerModelsCache[provId] || null;
    }


    function recentModelsFor(provId) {
      const list = cadAgentStatus?.config?.recent_models?.[provId];
      const extRecent = extensionsStudioAgent?.available_providers?.find(p => p && p.id === provId)?.recent_models;
      const merged = [
        ...(Array.isArray(list) ? list : []),
        ...(Array.isArray(extRecent) ? extRecent : []),
      ];
      return [...new Set(merged.filter(m => typeof m === "string" && m.trim()).map(m => m.trim()))];
    }

    /** Every model we know for a provider: live discovery first, then installed, then the built-in defaults. */
    function modelChoicesFor(provId, cacheKey = provId) {
      const meta = providerMeta(provId);
      const extProv = extensionsStudioAgent?.available_providers?.find(p => p && p.id === provId) || null;
      const installed = cachedLocalModels && ["ollama", "lmstudio", "opencode"].includes(provId)
        ? (cachedLocalModels[provId]?.models || []).map(id => ({ id, source: "live" }))
        : [];
      return normalizeModelItems(
        modelEntryFor(provId, cacheKey)?.items || [],
        installed,
        Array.isArray(meta?.model_items) ? meta.model_items : [],
        Array.isArray(meta?.models) ? meta.models : [],
        Array.isArray(extProv?.models) ? extProv.models : [],
        meta?.default_model ? [meta.default_model] : (extProv?.default_model ? [extProv.default_model] : []),
      );
    }

    /** The model to preselect when switching to a provider. */
    function defaultModelFor(provId, cacheKey = provId) {
      const cfg = cadAgentStatus?.config || {};
      if (cfg.ai_provider === provId && cfg.model) return cfg.model;
      const recent = recentModelsFor(provId)[0];
      if (recent) return recent;
      const choices = modelChoicesFor(provId, cacheKey);
      const isLocal = LOCAL_PROVIDERS.has(provId) || provId === "opencode";
      const installed = isLocal ? choices.find(c => c.source === "live") : null;
      return installed?.id || providerMeta(provId)?.default_model || choices[0]?.id || "";
    }


    function describeModelDiscovery(provId, entry, typedKey) {
      if (!providerSupportsDiscovery(provId)) return "";
      if (!entry) return providerNeedsKey(provId, typedKey) ? MODEL_KEY_HINT : "";
      const n = entry.items.length;
      const parts = [entry.live
        ? `${entry.cached ? "Cached" : "Live"} · ${n} model${n === 1 ? "" : "s"} from ${providerSourceName(provId)}`
        : (entry.needsApiKey ? MODEL_KEY_HINT : "Fallback defaults · Click Refresh Models, or type any model ID")];
      if (entry.note) parts.push(entry.note);
      if (entry.warning) parts.push(`⚠ ${entry.warning}`);
      return parts.join(" · ");
    }

    async function fetchProviderModels(provId, { force = false, apiKey = "", baseUrl = "" } = {}) {
      if (!provId) return null;
      const cacheKey = modelCacheKey(provId, { apiKey, baseUrl });
      const plain = !force && cacheKey === provId;
      if (plain && providerModelsCache[provId]) return providerModelsCache[provId];
      // Opening a picker and switching provider can both ask at once: share one request
      if (plain && providerModelsInflight[provId]) return providerModelsInflight[provId];
      const request = _requestProviderModels(provId, cacheKey, { force, apiKey, baseUrl });
      if (plain) {
        providerModelsInflight[provId] = request;
        request.finally(() => {
          if (providerModelsInflight[provId] === request) delete providerModelsInflight[provId];
        }).catch(() => {});
      }
      return request;
    }

    async function _requestProviderModels(provId, cacheKey, { force, apiKey, baseUrl }) {
      const seq = (providerModelsSeq[cacheKey] || 0) + 1;
      providerModelsSeq[cacheKey] = seq;
      let res;
      if (apiKey || baseUrl) {
        // Unsaved key or endpoint: send it in the body, never in the URL
        const body = { ai_provider: provId };
        if (baseUrl) body.base_url = baseUrl;
        if (apiKey) body.api_key = apiKey;
        if (force) body.refresh = true;
        res = await fetch("/api/cad-agent/models", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
      } else {
        res = await fetch(`/api/cad-agent/models?provider=${encodeURIComponent(provId)}&refresh=${force ? 1 : 0}`);
      }
      if (res.status === 403) throw new Error("Sign in with your API token or use localhost");
      const out = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(out.detail || `HTTP ${res.status}`);
      const entry = {
        items: normalizeModelItems(Array.isArray(out.models) ? out.models : [], Array.isArray(out.model_ids) ? out.model_ids : []),
        live: Boolean(out.live),
        cached: Boolean(out.cached),
        fetchedAt: out.fetched_at || null,
        note: typeof out.note === "string" ? out.note.trim() : "",
        warning: typeof out.warning === "string" ? out.warning.trim() : "",
        needsApiKey: Boolean(out.needs_api_key),
      };
      // A newer request for this slot already started: keep its answer, not this one
      if (providerModelsSeq[cacheKey] !== seq) return providerModelsCache[cacheKey] || entry;
      providerModelsCache[cacheKey] = entry;
      return entry;
    }

    /** Fold the model lists a connection test returns into the cache slot that test used. */
    function mergeTestConnectionModels(provId, ai, cacheKey = provId) {
      if (!provId || !ai) return false;
      const ids = [ai.available_models, ai.installed_models].flatMap(l => (Array.isArray(l) ? l : []))
        .map(id => ({ id, source: "live" }));
      const found = normalizeModelItems(Array.isArray(ai.model_items) ? ai.model_items : [], ids);
      if (!found.length) return false;
      const prev = providerModelsCache[cacheKey];
      providerModelsSeq[cacheKey] = (providerModelsSeq[cacheKey] || 0) + 1;
      providerModelsCache[cacheKey] = {
        note: "", warning: "", needsApiKey: false, ...(prev || {}),
        items: normalizeModelItems(found, prev?.items || []),
        live: true,
        cached: false,
        fetchedAt: Date.now() / 1000,
      };
      return true;
    }

    function modelSurfaceProvider(surface) {
      return document.getElementById(MODEL_SURFACES[surface].provider)?.value || "";
    }

    function setModelStatus(surface, text) {
      const el = document.getElementById(MODEL_SURFACES[surface].status);
      if (!el) return;
      el.textContent = text || "";
      el.style.display = text ? "block" : "none";
    }

    function markActiveModelChip(surface) {
      const s = MODEL_SURFACES[surface];
      const cur = (document.getElementById(s.input)?.value || "").trim();
      Array.from(document.getElementById(s.chips)?.children || []).forEach(chip => {
        chip.classList.toggle("active", chip.title === cur);
      });
    }

    /** An endpoint the user typed but has not saved, so the server cannot know it yet. */
    function unsavedBaseUrl(surface, provId) {
      const id = MODEL_SURFACES[surface].baseUrl;
      const typed = id ? (document.getElementById(id)?.value || "").trim() : "";
      if (!typed) return "";
      const cfg = cadAgentStatus?.config || {};
      const known = cfg.ai_provider === provId ? (cfg.base_url || "") : (providerMeta(provId)?.default_base_url || "");
      return typed === known ? "" : typed;
    }

    /** What a picker would send for discovery right now: provider, cloud-only key, unsaved endpoint, cache slot. */
    function modelSurfaceDraft(surface) {
      const provId = modelSurfaceProvider(surface);
      const apiKey = provId ? typedCloudKey(surface, provId) : "";
      const baseUrl = provId ? unsavedBaseUrl(surface, provId) : "";
      return { provId, apiKey, baseUrl, cacheKey: modelCacheKey(provId, { apiKey, baseUrl }) };
    }

    /** Fill one picker's datalist, quick chips, refresh button and status from what we know now. */
    function renderModelSurface(surface) {
      const s = MODEL_SURFACES[surface];
      const { provId, apiKey, cacheKey } = modelSurfaceDraft(surface);
      const input = document.getElementById(s.input);
      const choices = modelChoicesFor(provId, cacheKey);
      const listEl = document.getElementById(s.list);
      if (listEl) {
        listEl.replaceChildren(...choices.map(c => {
          const opt = document.createElement("option");
          opt.value = c.id;
          opt.textContent = formatModelLabel(c.id, c.label);
          return opt;
        }));
      }
      const chipsEl = document.getElementById(s.chips);
      if (chipsEl) {
        const cur = (input?.value || "").trim();
        const picks = modelChipPicks(provId, cur, choices, recentModelsFor(provId));
        chipsEl.replaceChildren(...(picks.length > 1 ? picks : []).map(c => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "cad-model-chip" + (c.id === cur ? " active" : "");
          btn.textContent = formatModelLabel(c.id, c.label);
          btn.title = c.id;
          btn.addEventListener("click", () => {
            cadConnectorFormDirty = true;
            if (input) input.value = c.id;
            markActiveModelChip(surface);
          });
          return btn;
        }));
      }
      const refreshBtn = document.getElementById(s.refresh);
      if (refreshBtn) refreshBtn.style.display = providerSupportsDiscovery(provId) ? "inline-flex" : "none";
      setModelStatus(surface, modelSurfaceLoading[surface] && modelSurfaceLoading[surface] === provId
        ? `Fetching models from ${providerSourceName(provId)}…`
        : describeModelDiscovery(provId, modelEntryFor(provId, cacheKey), apiKey));
      if (modelMenuState[surface]?.open) renderModelMenu(surface);
      if (surface === "cad" && modelMenuState.stage?.open) renderModelMenu("stage");
    }

    /** Ask the server for this picker's live model list without blocking the form. */
    async function refreshModelSurface(surface, { force = false } = {}) {
      const s = MODEL_SURFACES[surface];
      const { provId, apiKey, baseUrl, cacheKey } = modelSurfaceDraft(surface);
      const usable = provId && providerSupportsDiscovery(provId) && !providerNeedsKey(provId, apiKey);
      const fresh = !force && cacheKey === provId && providerModelsCache[provId];
      if (!usable || fresh) {
        resetModelSurfaceLoad(surface);
        renderModelSurface(surface);
        return modelEntryFor(provId, cacheKey);
      }
      const seq = ++modelSurfaceSeq[surface];
      const stillCurrent = () => seq === modelSurfaceSeq[surface] && modelSurfaceProvider(surface) === provId;
      modelSurfaceLoading[surface] = provId;
      setModelStatus(surface, `Fetching models from ${providerSourceName(provId)}…`);
      try {
        const entry = await fetchProviderModels(provId, { force, apiKey, baseUrl });
        if (!stillCurrent()) return null;
        modelSurfaceLoading[surface] = "";
        const input = document.getElementById(s.input);
        // Fill an empty, untouched field only: never replace a model the user typed
        if (input && !cadConnectorFormDirty && !input.value.trim() && entry?.items.length) {
          input.value = defaultModelFor(provId, cacheKey);
        }
        renderModelSurface(surface);
        return entry;
      } catch (err) {
        if (!stillCurrent()) return null;
        modelSurfaceLoading[surface] = "";
        renderModelSurface(surface);
        setModelStatus(surface, `Couldn't load models (${err.message}) · Type any model ID`);
        return null;
      }
    }

    // -----------------------------------------------------------------------
    // MODEL COMBOBOX: the full list on open (a native <datalist> hides everything
    // that doesn't match what is already typed), filtering as you type
    // -----------------------------------------------------------------------
    const modelMenuState = { cad: { open: false, filter: "", active: -1, items: [] }, onboard: { open: false, filter: "", active: -1, items: [] }, stage: { open: false, filter: "", active: -1, items: [] } };

    function modelMenuEls(surface) {
      const s = MODEL_SURFACES[surface];
      return {
        input: document.getElementById(s.input),
        menu: document.getElementById(s.menu),
        toggle: document.getElementById(s.toggle),
      };
    }

    /** Menu rows for a filter: matches on the id or its label; a typed id that isn't listed can be used as-is. */
    function modelMenuItems(surface, filter) {
      const { provId, cacheKey } = modelSurfaceDraft(surface);
      const choices = modelChoicesFor(provId, cacheKey);
      const recent = recentModelsFor(provId);
      const needle = String(filter || "").trim().toLowerCase();
      const rows = choices
        .map(c => ({
          id: c.id,
          label: formatModelLabel(c.id, c.label),
          tag: MODEL_SOURCE_TAGS[c.source] || (recent.includes(c.id) ? "Recent" : ""),
        }))
        .filter(r => !needle || r.id.toLowerCase().includes(needle) || r.label.toLowerCase().includes(needle));
      const typed = (modelMenuEls(surface).input?.value || "").trim();
      if (typed && !choices.some(c => c.id === typed)) rows.push({ id: typed, label: `Use custom model: ${typed}`, tag: "", custom: true });
      return rows;
    }

    function placeModelMenu(surface) {
      const { input, menu } = modelMenuEls(surface);
      const anchor = input?.parentElement || input;
      if (!anchor || !menu || typeof anchor.getBoundingClientRect !== "function") return;
      const r = anchor.getBoundingClientRect();
      if (r.bottom < 0 || r.top > window.innerHeight) { closeModelMenu(surface); return; } // scrolled away
      const below = window.innerHeight - r.bottom - 8;
      const above = r.top - 8;
      const up = below < 200 && above > below;
      const width = Math.max(r.width, 260);
      menu.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - width - 8))}px`;
      menu.style.width = `${Math.min(width, window.innerWidth - 16)}px`;
      menu.style.maxHeight = `${Math.max(120, Math.min(320, up ? above : below))}px`;
      menu.style.top = up ? "" : `${r.bottom + 4}px`;
      menu.style.bottom = up ? `${window.innerHeight - r.top + 4}px` : "";
    }

    function renderModelMenu(surface) {
      const st = modelMenuState[surface];
      const { input, menu } = modelMenuEls(surface);
      if (!menu) return;
      st.items = modelMenuItems(surface, st.filter);
      if (st.active >= st.items.length) st.active = st.items.length - 1;
      const cur = (input?.value || "").trim();
      const rows = st.items.map((item, i) => {
        const row = document.createElement("div");
        row.id = `${menu.id}-opt-${i}`;
        row.className = "model-menu-option" + (item.custom ? " custom" : "") + (i === st.active ? " active" : "");
        row.setAttribute("role", "option");
        row.setAttribute("aria-selected", String(item.id === cur));
        const name = document.createElement("span");
        name.className = "model-menu-label";
        name.textContent = item.label;
        row.appendChild(name);
        if (!item.custom) {
          const id = document.createElement("span");
          id.className = "model-menu-id";
          id.textContent = item.id;
          row.appendChild(id);
        }
        if (item.tag) {
          const tag = document.createElement("span");
          tag.className = "model-menu-tag";
          tag.textContent = item.tag;
          row.appendChild(tag);
        }
        // mousedown, not click: the input keeps focus, so its blur can't close the menu first
        row.addEventListener("mousedown", (e) => {
          e.preventDefault();
          chooseModelFromMenu(surface, item.id);
        });
        return row;
      });
      if (!st.items.length || (st.items.length === 1 && st.items[0].custom)) {
        const empty = document.createElement("div");
        empty.className = "model-menu-empty";
        empty.textContent = st.filter ? "No listed model matches" : "No models listed yet · type any model ID";
        rows.unshift(empty);
      }
      menu.replaceChildren(...rows);
      if (input) {
        if (st.active >= 0) input.setAttribute("aria-activedescendant", `${menu.id}-opt-${st.active}`);
        else input.removeAttribute("aria-activedescendant");
      }
      const activeRow = st.active >= 0 ? menu.children[rows.length - st.items.length + st.active] : null;
      activeRow?.scrollIntoView?.({ block: "nearest" });
    }

    function setModelMenuExpanded(surface, open) {
      const { input, menu, toggle } = modelMenuEls(surface);
      modelMenuState[surface].open = open;
      if (menu) menu.hidden = !open;
      input?.setAttribute("aria-expanded", String(open));
      toggle?.setAttribute("aria-expanded", String(open));
    }

    /** Open the menu; with no filter it lists every model for the provider, whatever the field holds. */
    function openModelMenu(surface, { filter = "" } = {}) {
      const st = modelMenuState[surface];
      st.filter = filter;
      st.active = -1;
      setModelMenuExpanded(surface, true);
      renderModelMenu(surface);
      placeModelMenu(surface);
    }

    function closeModelMenu(surface) {
      if (!modelMenuState[surface].open) return;
      setModelMenuExpanded(surface, false);
      modelMenuState[surface].active = -1;
      modelMenuEls(surface).input?.removeAttribute("aria-activedescendant");
    }

    function chooseModelFromMenu(surface, id) {
      const { input } = modelMenuEls(surface);
      cadConnectorFormDirty = true;
      if (input) input.value = id;
      if (surface === "stage") {
        document.getElementById("cadAiModel").value = id;
        void persistStage2AiSelection({ saveGlobal: true });
      }
      closeModelMenu(surface);
      markActiveModelChip(surface === "stage" ? "cad" : surface);
    }

    function handleModelMenuKey(surface, e) {
      const st = modelMenuState[surface];
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (!st.open) openModelMenu(surface);
        const n = st.items.length;
        if (!n) return;
        st.active = e.key === "ArrowDown" ? Math.min(st.active + 1, n - 1) : Math.max(st.active - 1, 0);
        renderModelMenu(surface);
      } else if (e.key === "Enter" && st.open) {
        e.preventDefault();
        if (st.active >= 0 && st.items[st.active]) chooseModelFromMenu(surface, st.items[st.active].id);
        else closeModelMenu(surface);
      } else if (e.key === "Escape" && st.open) {
        e.preventDefault();
        e.stopPropagation(); // close the menu, not the dialog around it
        closeModelMenu(surface);
      } else if (e.key === "Tab") {
        closeModelMenu(surface);
      }
    }

    function initModelCombobox(surface) {
      const { input, menu, toggle } = modelMenuEls(surface);
      if (!input || !menu) return;
      // Live in <body>: panels and the setup dialog clip (overflow) or re-anchor (backdrop-filter) fixed children
      if (menu.parentElement !== document.body) document.body.appendChild(menu);
      input.addEventListener("focus", () => openModelMenu(surface));
      input.addEventListener("input", () => openModelMenu(surface, { filter: input.value }));
      input.addEventListener("keydown", (e) => handleModelMenuKey(surface, e));
      input.addEventListener("blur", () => closeModelMenu(surface));
      toggle?.addEventListener("mousedown", (e) => e.preventDefault());
      toggle?.addEventListener("click", () => {
        if (modelMenuState[surface].open) {
          closeModelMenu(surface);
          return;
        }
        openModelMenu(surface);
        if (document.activeElement !== input) input.focus();
      });
      document.addEventListener("mousedown", (e) => {
        if (!modelMenuState[surface].open) return;
        const t = e.target;
        if (menu.contains(t) || t === input || (toggle && toggle.contains(t))) return;
        closeModelMenu(surface);
      }, true);
      const follow = () => { if (modelMenuState[surface].open) placeModelMenu(surface); };
      window.addEventListener("resize", follow);
      window.addEventListener("scroll", follow, true);
    }

    let cachedLocalModels = null;
    let cadConnectorFormDirty = false;
    let lastDisplayedCadJob = null;
    let lastMcpConfigData = null;
    let activeMcpConfigTab = "standard";

    async function ensureLocalModelsLoaded(force = false) {
      if (cachedLocalModels && !force) return cachedLocalModels;
      try {
        const res = await fetch("/api/cad-agent/local-models");
        if (res.ok) {
          cachedLocalModels = await res.json();
        }
      } catch (_) {}
      return cachedLocalModels;
    }

    function _captureConnectorDraftState() {
      return {
        obProv: document.getElementById("onboardAiProvider")?.value || "",
        obModel: document.getElementById("onboardAiModel")?.value || "",
        obCad: document.getElementById("onboardCadAdapter")?.value || "",
        cadProv: document.getElementById("cadAiProvider")?.value || "",
        cadModel: document.getElementById("cadAiModel")?.value || "",
        cadAdapter: selectedCadAdapter || "",
      };
    }

    function _restoreConnectorDraftState(draft) {
      if (!draft) return;
      const obProv = document.getElementById("onboardAiProvider");
      const obModel = document.getElementById("onboardAiModel");
      const obCad = document.getElementById("onboardCadAdapter");
      const cadProv = document.getElementById("cadAiProvider");
      const cadModel = document.getElementById("cadAiModel");
      if (obProv && draft.obProv && Array.from(obProv.options).some(o => o.value === draft.obProv)) {
        obProv.value = draft.obProv;
      }
      if (obCad && draft.obCad && Array.from(obCad.options).some(o => o.value === draft.obCad)) {
        obCad.value = draft.obCad;
      }
      if (cadProv && draft.cadProv && Array.from(cadProv.options).some(o => o.value === draft.cadProv)) {
        cadProv.value = draft.cadProv;
      }
      if (draft.cadAdapter) selectedCadAdapter = draft.cadAdapter;
      syncOnboardingStep2UI(false);
      if (obModel && draft.obModel) {
        obModel.value = draft.obModel;
        markActiveModelChip("onboard");
      }
      syncCadProviderFields(true);
      if (cadModel && draft.cadModel) {
        cadModel.value = draft.cadModel;
        markActiveModelChip("cad");
      }
    }

    let activeVisionStatus = null;
    let activeVisionActivity = null;
    let aiRigBannerClearTimer = null;

    function isAiRigHardwareActive() {
      return Boolean(activeVisionActivity?.active && activeVisionActivity?.phase !== "planning");
    }

    function renderAiRigLiveUI() {
      const vm = describeActiveVisionState(activeVisionActivity, activeVisionStatus);
      const banner = document.getElementById("aiRigLiveBanner");
      const titleEl = document.getElementById("aiRigLiveTitle");
      const modeBadge = document.getElementById("aiRigLiveModeBadge");
      const msgEl = document.getElementById("aiRigLiveMessage");
      const chipPose = document.getElementById("aiRigChipPose");
      const chipOptics = document.getElementById("aiRigChipOptics");
      const chipProg = document.getElementById("aiRigChipProgress");
      const chipBudget = document.getElementById("aiRigChipBudget");
      const progWrap = document.getElementById("aiRigLiveProgressWrap");
      const progFill = document.getElementById("aiRigLiveProgressFill");
      const btnEstop = document.getElementById("btnAiRigEstop");
      const btnAddShots = document.getElementById("btnAiRigAddShots");
      const btnDisarm = document.getElementById("btnAiRigQuickDisarm");

      if (banner) {
        banner.hidden = !vm.visible;
        if (vm.visible) {
          banner.className = `ai-rig-banner tone-${vm.tone}`;
          if (titleEl) titleEl.textContent = vm.headline;
          if (modeBadge) {
            modeBadge.textContent = vm.modeLabel;
            modeBadge.className = `badge ${vm.tone === "ok" ? "b-pass" : (vm.tone === "bad" ? "b-reject" : (vm.tone === "plan" ? "b-a" : "b-warn"))}`;
          }
          if (msgEl) msgEl.textContent = vm.detail;
          if (chipPose) { chipPose.hidden = !vm.poseText; chipPose.textContent = vm.poseText; }
          if (chipOptics) { chipOptics.hidden = !vm.opticsText; chipOptics.textContent = vm.opticsText; }
          if (chipProg) { chipProg.hidden = !vm.progressText; chipProg.textContent = vm.progressText; }
          if (chipBudget) { chipBudget.hidden = !vm.budgetText; chipBudget.textContent = vm.budgetText; }
          if (progWrap && progFill) {
            progWrap.hidden = !vm.progressText;
            progFill.style.width = `${vm.progressPct}%`;
          }
          if (btnAddShots) {
            const avEnabled = Boolean(activeVisionStatus?.control_enabled ?? activeVisionStatus?.env_enabled);
            const curMax = Math.max(1, Number(activeVisionStatus?.max_shots || 12));
            const maxCap = Math.max(24, Number(activeVisionStatus?.max_shots_user_cap || 100));
            btnAddShots.hidden = !(avEnabled && curMax < maxCap);
          }
          if (btnEstop) btnEstop.hidden = !vm.canStop;
          if (btnDisarm) btnDisarm.hidden = !vm.canDisarm;
          const btnDismiss = document.getElementById("btnAiRigDismiss");
          if (btnDismiss) {
            const ph = String(activeVisionActivity?.phase || "").toLowerCase();
            btnDismiss.hidden = !(activeVisionActivity && !activeVisionActivity.active && (ph === "error" || ph === "aborted"));
          }
        }
      }

      const navChip = document.getElementById("navAiRigChip");
      const navChipTxt = document.getElementById("navAiRigChipText");
      if (navChip && navChipTxt) {
        navChip.hidden = !vm.navChipVisible;
        navChip.className = `status-chip ${vm.navChipTone === "ai-live" ? "ai-live" : (vm.navChipTone === "cyan" ? "" : "warn")}`.trim();
        navChipTxt.textContent = vm.navChipText;
      }

      const rigNotice = document.getElementById("rigAiActiveNotice");
      const rigNoticeTxt = document.getElementById("rigAiActiveText");
      if (rigNotice && rigNoticeTxt) {
        rigNotice.hidden = !vm.isHardwareMoving;
        if (vm.isHardwareMoving) {
          rigNoticeTxt.textContent = vm.detail || "AI is controlling the rig — manual jog locked.";
        }
      }

      const avLine = document.getElementById("avLiveActionLine");
      if (avLine) {
        const showLine = vm.visible && (vm.isHardwareMoving || vm.isPlanning || vm.tone === "ok" || vm.tone === "warn" || vm.tone === "bad");
        avLine.hidden = !showLine;
        if (showLine) {
          const extras = [vm.poseText, vm.opticsText || formatActiveVisionOptics(activeVisionActivity?.optics)].filter(Boolean).join(" · ");
          avLine.textContent = extras ? `${vm.detail} (${extras})` : vm.detail;
          avLine.style.color = vm.tone === "bad" ? "var(--red)" : (vm.tone === "ok" ? "var(--green)" : (vm.tone === "live" ? "#fde68a" : "var(--cyan)"));
        }
      }
      syncScanViewportRigOverlay(lastRigSnapshot, lastAutoScanState);
    }

    function applyActiveVisionActivity(act) {
      if (aiRigBannerClearTimer) {
        clearTimeout(aiRigBannerClearTimer);
        aiRigBannerClearTimer = null;
      }
      activeVisionActivity = (act && typeof act === "object" && act.phase) ? act : null;
      const phase = String(activeVisionActivity?.phase || "").toLowerCase();
      const persistUntilDismiss = phase === "error" || phase === "aborted";
      if (activeVisionActivity && !activeVisionActivity.active && !persistUntilDismiss) {
        const delayMs = phase === "completed" ? 4500 : 6500;
        aiRigBannerClearTimer = setTimeout(() => {
          aiRigBannerClearTimer = null;
          if (activeVisionActivity && !activeVisionActivity.active) {
            activeVisionActivity = null;
            renderAiRigLiveUI();
            renderActiveVisionBar(activeVisionStatus);
          }
        }, delayMs);
      }
      renderAiRigLiveUI();
      renderActiveVisionBar(activeVisionStatus);
      renderRigState(lastRigSnapshot, lastAutoScanState);
    }

    async function triggerAiRigEmergencyStop(btnEl) {
      return withButtonBusy(btnEl, "Stopping…", async () => {
        try {
          const res = await fetch("/api/rig/jog", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ stop: true }),
          });
          if (!res.ok) {
            const err = await res.json().catch(() => ({ detail: res.statusText }));
            showRigStopFailedAlert(err.detail || res.statusText);
            return;
          }
          renderRigState(await res.json(), null);
          showToast("Emergency Stop Sent", "AI rig motion halted.", "warn", 5000);
        } catch (err) {
          showRigStopFailedAlert(err?.message || "Network error sending stop command");
        }
      });
    }

    function renderAiRigConsentCard(data) {
      const badge = document.getElementById("cadAiRigConsentBadge");
      const noteEl = document.getElementById("cadAiRigConsentNote");
      const btn = document.getElementById("btnToggleAiRigConsent");
      if (!badge && !btn && !noteEl) return;
      const src = String(data?.ai_rig_control_source || "default_off");
      const enabled = Boolean(data?.ai_rig_control_enabled);
      if (src === "env_enabled") {
        if (badge) { badge.className = "badge b-pass"; badge.textContent = "Enabled (Env)"; }
        if (noteEl) {
          noteEl.hidden = false;
          noteEl.textContent = "Enabled via host env ORBITSCAN_ALLOW_AI_RIG_CONTROL=1. Per-session arming is still required.";
        }
        if (btn) { btn.disabled = true; btn.className = "sm ghost"; btn.textContent = "Enabled via Host Env"; }
      } else if (src === "env_disabled") {
        if (badge) { badge.className = "badge b-muted"; badge.textContent = "Locked Off (Env)"; }
        if (noteEl) {
          noteEl.hidden = false;
          noteEl.textContent = "Locked OFF by host env ORBITSCAN_ALLOW_AI_RIG_CONTROL=0.";
        }
        if (btn) { btn.disabled = true; btn.className = "sm ghost"; btn.textContent = "Locked Off by Host Env"; }
      } else if (enabled) {
        if (badge) { badge.className = "badge b-pass"; badge.textContent = "Enabled"; }
        if (noteEl) {
          noteEl.hidden = false;
          noteEl.textContent = "Allowed in Settings. Arm each project individually before an AI job can move the rig.";
        }
        if (btn) { btn.disabled = false; btn.className = "sm ghost"; btn.textContent = "Disable AI Rig Control"; }
      } else {
        if (badge) { badge.className = "badge b-muted"; badge.textContent = "Off by Default"; }
        if (noteEl) {
          noteEl.hidden = false;
          noteEl.textContent = "Disabled by default for hardware safety. Enable here (or set ORBITSCAN_ALLOW_AI_RIG_CONTROL=1).";
        }
        if (btn) { btn.disabled = false; btn.className = "sm emerald"; btn.textContent = "Enable AI Rig Control"; }
      }
    }

    async function toggleAiRigControlConsent(btnEl) {
      const src = String(cadAgentStatus?.ai_rig_control_source || "default_off");
      if (src === "env_disabled" || src === "env_enabled") {
        showToast("Controlled by host environment", "AI rig control is currently pinned by ORBITSCAN_ALLOW_AI_RIG_CONTROL.", "warn", 6000);
        return false;
      }
      const enabling = !Boolean(cadAgentStatus?.ai_rig_control_enabled);
      const askConfirm = typeof window !== "undefined" && typeof window.confirm === "function"
        ? window.confirm.bind(window)
        : null;
      if (enabling && askConfirm && !askConfirm(
        "Allow armed AI CAD jobs to command your AutoRig turntable, elevation arm (15°–65°), torch, zoom, and camera shutter?\n\n"
        + "Every project still requires explicit per-session arming and enforces a hard shot budget."
      )) {
        return false;
      }
      if (!enabling && askConfirm && !askConfirm(
        "Disable AI rig control in Settings? Armed sessions will immediately be blocked from moving the rig until re-enabled."
      )) {
        return false;
      }
      return await withButtonBusy(btnEl, enabling ? "Enabling…" : "Disabling…", async () => {
        const res = await fetch("/api/cad-agent/ai-rig-control-consent", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: enabling, acknowledged_risk: enabling }),
        });
        if (handleCadAgentForbidden(res)) return false;
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Could not update AI rig control", err.detail || res.statusText, "error", 7000);
          return false;
        }
        const statusData = await res.json().catch(() => null);
        if (statusData) {
          cadAgentStatus = statusData;
          renderAiRigConsentCard(statusData);
        } else {
          await fetchCadAgentStatus(false);
        }
        if (currentSession?.id) await fetchActiveVisionStatus(currentSession.id);
        showToast(
          enabling ? "AI Rig Control Enabled ✓" : "AI Rig Control Disabled",
          enabling ? "Arm a specific project below to let AI capture targeted close-ups." : "All AI rig movement is now locked off.",
          enabling ? "ok" : "info",
          5000
        );
        return true;
      });
    }

    function renderActiveVisionBar(avStatus) {
      const badge = document.getElementById("avStatusBadge");
      const budgetText = document.getElementById("avShotBudgetText");
      const budgetFill = document.getElementById("avShotBudgetFill");
      const armBtn = document.getElementById("btnToggleActiveVisionArm");
      const maxSel = document.getElementById("avMaxShotsSelect");
      const add6Btn = document.getElementById("btnAvAddShots6");
      const add12Btn = document.getElementById("btnAvAddShots12");
      const resetBtn = document.getElementById("btnAvResetShots");
      const quickBtn = document.getElementById("btnAvEnableConsentQuick");
      const noteEl = document.getElementById("avRigReadinessNote");
      if (!badge && !armBtn) return;

      const sid = currentSession?.id;
      if (!sid || !avStatus) {
        if (badge) { badge.className = "badge b-muted"; badge.textContent = "Off"; }
        if (budgetText) budgetText.textContent = "0 / 12 shots";
        if (budgetFill) budgetFill.style.width = "0%";
        if (armBtn) { armBtn.disabled = true; armBtn.className = "sm ghost"; armBtn.textContent = "Arm AI Rig Control"; }
        if (maxSel) maxSel.disabled = true;
        if (add6Btn) add6Btn.disabled = true;
        if (add12Btn) add12Btn.disabled = true;
        if (resetBtn) resetBtn.disabled = true;
        if (quickBtn) quickBtn.hidden = true;
        if (noteEl) noteEl.textContent = sid ? "Checking Active Vision status…" : "Open a project to arm AI rig control.";
        return;
      }

      const src = String(avStatus.control_source || (avStatus.env_enabled ? "env_enabled" : "default_off"));
      const controlEnabled = Boolean(avStatus.control_enabled ?? avStatus.env_enabled);
      const armed = Boolean(avStatus.session_armed);
      const used = Math.max(0, Number(avStatus.shots_used || 0));
      const maxShots = Math.max(1, Number(avStatus.max_shots || 12));
      const maxCap = Math.max(24, Number(avStatus.max_shots_user_cap || 100));
      const pct = Math.min(100, Math.round((used / maxShots) * 100));

      if (budgetText) budgetText.textContent = `${used} / ${maxShots} shots`;
      if (budgetFill) {
        budgetFill.style.width = `${pct}%`;
        budgetFill.style.background = pct >= 100 ? "var(--red)" : (pct >= 75 ? "var(--amber)" : "var(--cyan)");
      }
      if (maxSel && document.activeElement !== maxSel) {
        const strMax = String(maxShots);
        const matchOpt = Array.from(maxSel.options || []).some(o => String(o.value) === strMax);
        if (!matchOpt) {
          const opt = document.createElement("option");
          opt.value = strMax;
          opt.textContent = `${strMax} shots`;
          maxSel.appendChild(opt);
        }
        maxSel.value = strMax;
      }

      if (!controlEnabled) {
        if (badge) { badge.className = "badge b-muted"; badge.textContent = src === "env_disabled" ? "Locked Off" : "Disabled"; }
        if (armBtn) { armBtn.disabled = true; armBtn.className = "sm ghost"; armBtn.textContent = "Arm AI Rig Control"; }
        if (maxSel) maxSel.disabled = true;
        if (add6Btn) add6Btn.disabled = true;
        if (add12Btn) add12Btn.disabled = true;
        if (resetBtn) resetBtn.disabled = true;
        if (quickBtn) quickBtn.hidden = src !== "default_off";
        if (noteEl) {
          noteEl.textContent = src === "env_disabled"
            ? "Locked OFF by host env ORBITSCAN_ALLOW_AI_RIG_CONTROL=0."
            : "Enable AI Rig Control in AI & CAD Connector Settings to arm this project.";
        }
        return;
      }

      if (quickBtn) quickBtn.hidden = true;
      if (maxSel) maxSel.disabled = false;
      if (add6Btn) add6Btn.disabled = maxShots >= maxCap;
      if (add12Btn) add12Btn.disabled = maxShots >= maxCap;
      if (resetBtn) resetBtn.disabled = used === 0;
      if (armed) {
        const sameActive = Boolean(activeVisionActivity?.active && activeVisionActivity?.session_id === sid);
        if (badge) {
          if (sameActive && activeVisionActivity.phase === "planning") {
            badge.className = "badge b-a";
            badge.textContent = "AI Planning";
          } else if (sameActive) {
            badge.className = "badge b-warn";
            badge.textContent = "AI Active";
          } else {
            badge.className = "badge b-pass";
            badge.textContent = "Armed";
          }
        }
        if (armBtn) { armBtn.disabled = false; armBtn.className = "sm amber"; armBtn.textContent = "Disarm AI Rig"; }
      } else {
        if (badge) { badge.className = "badge b-muted"; badge.textContent = "Disarmed"; }
        if (armBtn) { armBtn.disabled = false; armBtn.className = "sm emerald"; armBtn.textContent = "Arm AI Rig Control"; }
      }

      const readiness = [];
      readiness.push(avStatus.rig_connected ? "Rig connected" : "Rig offline");
      readiness.push(avStatus.arm_homed ? "Arm homed" : "Arm unhomed");
      readiness.push(avStatus.phone_connected ? "Phone ready" : "Phone offline");
      if (avStatus.stop_requested) readiness.push("E-Stop active");
      else if (avStatus.busy) readiness.push("Busy");
      if (noteEl) noteEl.textContent = readiness.join(" · ");
      syncStudioShellState();
    }

    async function fetchActiveVisionStatus(sessionIdArg) {
      const sid = sessionIdArg || currentSession?.id;
      if (!sid) {
        activeVisionStatus = null;
        renderActiveVisionBar(null);
        if (currentSession) renderAutopilotUI(currentSession);
        return null;
      }
      try {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(sid)}/active-vision/status`);
        if (!res.ok) return null;
        const data = await res.json();
        if (currentSession?.id !== sid) return null;
        activeVisionStatus = data;
        renderActiveVisionBar(data);
        renderAutopilotUI(currentSession);
        if (preflightModalRef) preflightModalRef.refresh();
        if (data.activity !== undefined) {
          if (data.activity) {
            applyActiveVisionActivity(data.activity);
          } else if (activeVisionActivity?.active) {
            applyActiveVisionActivity(null);
          } else {
            renderAiRigLiveUI();
          }
        } else {
          renderAiRigLiveUI();
        }
        return data;
      } catch (err) {
        if (err instanceof ProjectChanged) return null;
        return null;
      }
    }

    async function toggleActiveVisionArm(btnEl) {
      const sid = currentSession?.id;
      if (!sid) return;
      const curArmed = Boolean(activeVisionStatus?.session_armed);
      const maxShots = Number(document.getElementById("avMaxShotsSelect")?.value || 12);
      const askConfirm = typeof window !== "undefined" && typeof window.confirm === "function"
        ? window.confirm.bind(window)
        : null;
      if (!curArmed && askConfirm && !askConfirm(
        `Arm AI Rig Control for this project (budget: ${maxShots} shots)?\n\n`
        + "Keep hands and cables clear of the turntable and elevation arm."
      )) {
        return;
      }
      await withButtonBusy(btnEl, curArmed ? "Disarming…" : "Arming…", async () => {
        const body = curArmed
          ? { armed: false }
          : { armed: true, confirm_hardware: true, max_shots: maxShots };
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(sid)}/active-vision/arm`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (handleCadAgentForbidden(res)) return;
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Active Vision arm update failed", err.detail || res.statusText, "error", 7000);
          return;
        }
        await fetchActiveVisionStatus(sid);
        showToast(
          curArmed ? "AI Rig Disarmed" : "AI Rig Armed ✓",
          curArmed ? "This project can no longer trigger AI rig moves." : `Budget set to ${maxShots} close-up shots.`,
          curArmed ? "info" : "ok",
          4500
        );
      });
    }

    async function updateActiveVisionBudget({ maxShots = null, addShots = null, deltaShots = null } = {}, btnEl = null) {
      const sid = currentSession?.id;
      if (!sid) return false;
      const body = deltaShots !== null
        ? { delta_shots: Math.round(Number(deltaShots)) }
        : addShots !== null
          ? { add_shots: Math.round(Number(addShots)) }
          : { max_shots: Math.round(Number(maxShots)) };
      const run = async () => {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(sid)}/active-vision/budget`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (handleCadAgentForbidden(res)) return false;
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Could not update photo allowance", err.detail || res.statusText, "error", 6000);
          return false;
        }
        const out = await res.json();
        const outMax = out.max_shots !== undefined && out.max_shots !== null ? Number(out.max_shots) : 12;
        const outUsed = Number(out.shots_used ?? 0);
        const outRem = out.shots_remaining !== undefined && out.shots_remaining !== null
          ? Number(out.shots_remaining)
          : Math.max(0, outMax - outUsed);
        if (currentSession?.id === sid && activeVisionStatus) {
          activeVisionStatus.shots_used = outUsed;
          activeVisionStatus.max_shots = outMax;
          activeVisionStatus.shots_remaining = outRem;
          if (Number.isFinite(Number(out.max_shots_user_cap))) {
            activeVisionStatus.max_shots_user_cap = Number(out.max_shots_user_cap);
          }
          renderActiveVisionBar(activeVisionStatus);
          renderAutopilotUI(currentSession);
          renderAiRigLiveUI();
        }
        await fetchActiveVisionStatus(sid);
        showToast("AI photo allowance updated", `Now ${outUsed} / ${outMax} shots (${outRem} remaining).`, "ok", 4000);
        return true;
      };
      return btnEl ? withButtonBusy(btnEl, "Updating…", run) : run();
    }

    async function resetActiveVisionShots(btnEl) {
      const sid = currentSession?.id;
      if (!sid || !activeVisionStatus) return;
      const curArmed = Boolean(activeVisionStatus.session_armed);
      const maxShots = Number(document.getElementById("avMaxShotsSelect")?.value || activeVisionStatus.max_shots || 12);
      await withButtonBusy(btnEl, "Resetting…", async () => {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(sid)}/active-vision/arm`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            armed: curArmed,
            confirm_hardware: curArmed,
            max_shots: maxShots,
            reset_counter: true,
          }),
        });
        if (handleCadAgentForbidden(res)) return;
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Could not reset shot budget", err.detail || res.statusText, "error", 6000);
          return;
        }
        await fetchActiveVisionStatus(sid);
        showToast("Shot budget reset", `Reset to 0 / ${maxShots} shots.`, "info", 3500);
      });
    }

    function syncCadManualPromoteBar(job) {
      const bar = document.getElementById("cadManualPromoteBar");
      const textEl = document.getElementById("cadManualPromoteText");
      const btnEl = document.getElementById("btnCadManualPromote");
      if (!bar) return;
      if (!job) {
        bar.hidden = true;
        bar.style.display = "none";
        if (textEl) textEl.textContent = "";
        if (btnEl) {
          btnEl.dataset.mode = "promote";
          btnEl.textContent = "Replace Project CAD";
          btnEl.className = "sm amber";
        }
        return;
      }
      const stLower = String(job.status || "").toLowerCase();
      const isBusy = ["queued", "running", "waiting_input"].includes(stLower);
      const hasStl = Boolean(cadJobStlUrl(job)) || Boolean(job.failure_guidance?.has_draft_cad);
      const sameSession = Boolean(currentSession && currentSession.id === job.scan_id);
      const activeProjectJobId = sameSession && currentSession?.cad_rebuild?.promoted !== false
        ? currentSession?.cad_rebuild?.job_id
        : null;
      const shouldShow = !isBusy && hasStl && (
        job.promoted === false || job.promoted == null || (sameSession && activeProjectJobId !== job.id)
      );
      if (!shouldShow) {
        bar.hidden = true;
        bar.style.display = "none";
        if (textEl) textEl.textContent = "";
        return;
      }
      const canOverride = typeof canOverrideCadQaGate === "function"
        && canOverrideCadQaGate(job, { hasDraftStl: hasStl });
      bar.hidden = false;
      bar.style.display = "flex";
      if (btnEl) {
        if (canOverride) {
          btnEl.dataset.mode = "override";
          btnEl.textContent = "✓ Override QA & Accept CAD";
          btnEl.className = "sm emerald";
        } else {
          btnEl.dataset.mode = "promote";
          btnEl.textContent = "Replace Project CAD";
          btnEl.className = "sm amber";
        }
      }
      if (textEl) {
        const grade = job.deviation?.grade ? ` (Grade ${String(job.deviation.grade).toUpperCase()})` : "";
        if (job.promoted === false) {
          textEl.textContent = `This build was held by automatic QA${grade} and did not replace your project's active CAD. If the 3D shape looks right, you can override QA and accept it.`;
        } else if (job.promoted == null) {
          textEl.textContent = "This job left a built CAD draft on disk before stopping — click Replace Project CAD to promote it.";
        } else {
          textEl.textContent = `This finished build${grade} is not the project's currently active CAD.`;
        }
      }
    }

    async function handleOverrideQaGate(btnEl, targetJob = null) {
      const job = targetJob || activeCadJobObj || lastDisplayedCadJob;
      if (!job?.id) return;
      const dev = job.deviation && typeof job.deviation === "object" ? job.deviation : {};
      const qa = job.printability && typeof job.printability === "object" ? job.printability : {};
      const gradeTxt = dev.grade ? String(dev.grade).toUpperCase() : "FAIL";
      const p95Txt = typeof dev.p95_mm === "number" && Number.isFinite(dev.p95_mm) ? `${dev.p95_mm.toFixed(2)} mm` : "—";
      const medVal = dev.cad_to_scan_median_mm ?? dev.median_mm;
      const medTxt = typeof medVal === "number" && Number.isFinite(medVal) ? `${medVal.toFixed(2)} mm` : "—";
      const warnings = [];
      if (qa.watertight === false) warnings.push("WARNING: mesh is NOT watertight — check in your slicer before printing.");
      if (qa.printable === false) warnings.push("WARNING: automatic FDM printability checks flagged warnings.");
      const warnBlock = warnings.length ? `\n\n${warnings.join("\n")}` : "";
      const askConfirm = typeof window !== "undefined" && typeof window.confirm === "function"
        ? window.confirm.bind(window)
        : null;
      if (askConfirm && !askConfirm(
        `Override automatic QA gate and accept job ${job.id} as your project's active CAD?\n\n`
        + `Measured Grade: ${gradeTxt} · P95: ${p95Txt} · Median: ${medTxt}\n`
        + "The raw deviation numbers remain recorded honestly alongside your override."
        + warnBlock
      )) {
        return;
      }
      await withButtonBusy(btnEl, "Accepting…", async () => {
        const res = await projectFetch(`/api/cad-agent/jobs/${encodeURIComponent(job.id)}/override-qa`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ confirm_override: true }),
        });
        if (handleCadAgentForbidden(res)) return;
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("QA override failed", err.detail || res.statusText, "error", 7000);
          return;
        }
        const out = await res.json();
        const sid = job.scan_id || currentSession?.id;
        if (sid) {
          const sResp = await projectFetch(`/api/sessions/${encodeURIComponent(sid)}`);
          if (sResp.ok) {
            const freshSession = await sResp.json();
            if (currentSession?.id === sid) {
              currentSession = freshSession;
              syncCadViewportFromSession(currentSession, true);
            }
          }
        }
        await fetchCadAgentStatus(false);
        await selectCadAgentJob(job.id);
        const cleared = Array.isArray(out.removed_stale_files) && out.removed_stale_files.length
          ? ` Cleared stale: ${out.removed_stale_files.join(", ")}.`
          : "";
        showToast("QA Gate Overridden — CAD Accepted ✓", `Job ${job.id} is now active.${cleared}`, "ok", 6000);
      });
    }

    async function handleManualPromoteCadJob(btnEl) {
      const job = activeCadJobObj || lastDisplayedCadJob;
      if (!job?.id) return;
      const askConfirm = typeof window !== "undefined" && typeof window.confirm === "function"
        ? window.confirm.bind(window)
        : null;
      if (askConfirm && !askConfirm(
        `Replace this project's active CAD files with job ${job.id}?\n\n`
        + "Any older sibling STEP / 3MF files from a previous job that are not in this build will be cleared."
      )) {
        return;
      }
      await withButtonBusy(btnEl, "Promoting…", async () => {
        const res = await projectFetch(`/api/cad-agent/jobs/${encodeURIComponent(job.id)}/promote`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
        if (handleCadAgentForbidden(res)) return;
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Promote failed", err.detail || res.statusText, "error", 7000);
          return;
        }
        const out = await res.json();
        const sid = job.scan_id || currentSession?.id;
        if (sid) {
          const sResp = await projectFetch(`/api/sessions/${encodeURIComponent(sid)}`);
          if (sResp.ok) {
            const freshSession = await sResp.json();
            if (currentSession?.id === sid) {
              currentSession = freshSession;
              syncCadViewportFromSession(currentSession, true);
            }
          }
        }
        await fetchCadAgentStatus(false);
        await selectCadAgentJob(job.id);
        const cleared = Array.isArray(out.removed_stale_files) && out.removed_stale_files.length
          ? ` Cleared stale: ${out.removed_stale_files.join(", ")}.`
          : "";
        showToast("Project CAD replaced ✓", `Job ${job.id} is now active.${cleared}`, "ok", 6000);
      });
    }

    /** Ask, then turn local agent runs on. True only when the server agreed. */
    async function grantLocalAgentExecConsent(btnEl) {
      if (cadAgentStatus?.code_exec_source === "env_disabled") {
        showToast("Local runs are locked off", "This Mac sets ORBITSCAN_ALLOW_CAD_CODE_EXEC=0, so OrbitScan can't launch local agents.", "warn", 7000);
        return false;
      }
      const ok = window.confirm(
        "Allow OrbitScan Studio to launch local AI agent CLIs (Claude Code, OpenCode, T3 Code) and local CAD compilers on this Mac?\n\n"
        + "This is OFF by default for security and can be turned off at any time."
      );
      if (!ok) return false;
      const draft = _captureConnectorDraftState();
      const prevDirty = cadConnectorFormDirty;
      cadConnectorFormDirty = true;
      const granted = await withButtonBusy(btnEl, "Enabling…", async () => {
        const res = await fetch("/api/cad-agent/execution-consent", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: true, acknowledged_risk: true }),
        });
        if (!res.ok) {
          cadConnectorFormDirty = prevDirty;
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Could not enable local execution", err.detail || res.statusText, "error", 7000);
          return false;
        }
        await fetchCadAgentStatus(false);
        _restoreConnectorDraftState(draft);
        if (cadAgentStatus && cadAgentStatus.code_exec_enabled === false) {
          showToast("Local runs are still off", "The server did not turn local execution on.", "warn", 7000);
          return false;
        }
        showToast("1-Click Agent Execution Enabled ✓", "OrbitScan can now run your selected local AI & CAD tools directly.", "ok", 5000);
        return true;
      });
      return granted === true;
    }

    async function revokeLocalAgentExecConsent(btnEl) {
      const ok = window.confirm(
        "Disable local AI agent CLI & CAD compiler execution on this Mac?\n\n"
        + "New jobs will pause in External Agent Handoff mode until you re-enable consent or set ORBITSCAN_ALLOW_CAD_CODE_EXEC=1."
      );
      if (!ok) return;
      const draft = _captureConnectorDraftState();
      const prevDirty = cadConnectorFormDirty;
      cadConnectorFormDirty = true;
      await withButtonBusy(btnEl, "Disabling…", async () => {
        const res = await fetch("/api/cad-agent/execution-consent", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: false, acknowledged_risk: false }),
        });
        if (!res.ok) {
          cadConnectorFormDirty = prevDirty;
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Could not disable local execution", err.detail || res.statusText, "error", 7000);
          return;
        }
        await fetchCadAgentStatus(false);
        _restoreConnectorDraftState(draft);
        showToast("Local Execution Disabled", "OrbitScan returned to safe External MCP Handoff mode (OFF by default).", "info", 5000);
      });
    }

    function syncOnboardingStep2UI(preferDetected = false) {
      const data = cadAgentStatus;
      const aiSel = document.getElementById("onboardAiProvider");
      const modelSel = document.getElementById("onboardAiModel");
      const cadSel = document.getElementById("onboardCadAdapter");
      const keyRow = document.getElementById("onboardApiKeyRow");
      const badgesEl = document.getElementById("onboardDetectBadges");
      const recBtn = document.getElementById("btnOnboardUseRecommended");
      const execBadge = document.getElementById("onboardExecModeBadge");
      const execHint = document.getElementById("onboardExecHintBox");
      if (!aiSel || !modelSel || !cadSel) return;

      const det = data?.detected_local || {};
      const adapters = Array.isArray(data?.cad_adapters) ? data.cad_adapters : [];

      if (badgesEl) {
        const pills = [];
        if (det.claude_code) pills.push(`<span class="badge b-pass">Claude Code CLI ✓</span>`);
        if (det.opencode) pills.push(`<span class="badge b-pass">OpenCode CLI ✓</span>`);
        if (det.t3_code) pills.push(`<span class="badge b-pass">T3 Code (Antigravity/Claude/OpenCode) ✓</span>`);
        if (det.ollama_installed) pills.push(`<span class="badge b-a">Ollama Installed</span>`);
        const availCads = adapters.filter(a => a.available);
        availCads.slice(0, 3).forEach(a => pills.push(`<span class="badge b-pass">${escHtml(a.name)} ✓</span>`));
        if (!pills.length) pills.push(`<span class="badge b-muted">Cloud API / External MCP Ready</span>`);
        badgesEl.innerHTML = pills.join(" ");
      }
      if (recBtn) {
        const recProv = det.recommended_provider || "t3_code";
        const recCad = det.recommended_cad_adapter || "solidcraft";
        recBtn.textContent = recProv === "t3_code"
          ? `✨ Use Recommended (T3 + Neon + ${recCad === "solidcraft" ? "SolidCraft" : recCad})`
          : `✨ Use Recommended (${recProv} + ${recCad})`;
      }

      // Label detected CAD programs cleanly inside dropdown
      Array.from(cadSel.options).forEach(opt => {
        const ad = adapters.find(a => a.id === opt.value);
        if (ad) {
          opt.textContent = ad.available ? `${ad.name} — Detected ✓` : ad.name;
        }
      });

      // On cold start (not yet saved), auto-preselect detected local stack if requested and form isn't dirty
      if (preferDetected && !cadConnectorFormDirty && data && data.configured === false) {
        if (det.recommended_provider && Array.from(aiSel.options).some(o => o.value === det.recommended_provider)) {
          aiSel.value = det.recommended_provider;
        }
        if (det.recommended_cad_adapter && Array.from(cadSel.options).some(o => o.value === det.recommended_cad_adapter)) {
          cadSel.value = det.recommended_cad_adapter;
        }
      }

      const provId = aiSel.value || "t3_code";
      const provObj = providerMeta(provId);
      if (["ollama", "lmstudio", "opencode"].includes(provId) && !cachedLocalModels) {
        // Re-sync only when the list arrived, so a failed probe cannot loop
        ensureLocalModelsLoaded(false).then((loaded) => {
          if (loaded && onboardingModal?.classList.contains("show") && onboardingStep === 2) {
            syncOnboardingStep2UI(false);
          }
        });
      }
      // Free-text model: keep what is there unless it is empty or belongs to the previous provider
      const prevProv = modelSel.dataset.provider || "";
      if (!modelSel.value.trim() || (prevProv && prevProv !== provId)) {
        modelSel.value = defaultModelFor(provId);
      }
      modelSel.dataset.provider = provId;
      renderModelSurface("onboard");

      if (keyRow) {
        keyRow.style.display = provObj?.requires_api_key ? "flex" : "none";
      }

      const codeExec = Boolean(data?.code_exec_enabled);
      const isHarnessProv = ["t3_code", "claude_code", "opencode"].includes(provId);
      if (execBadge) {
        if (isHarnessProv && codeExec) {
          execBadge.className = "badge b-pass";
          execBadge.textContent = "⚡ Live 1-Click In-App Execution Active";
        } else if (isHarnessProv) {
          execBadge.className = "badge b-warn";
          execBadge.textContent = "Execution Consent Needed for 1-Click Run";
        } else if (provId === "external_agent") {
          execBadge.className = "badge b-a";
          execBadge.textContent = "External MCP Agent Bridge";
        } else {
          execBadge.className = "badge b-a";
          execBadge.textContent = "Direct API / Local Model";
        }
      }
      const disBtn = document.getElementById("btnOnboardDisableExec");
      if (disBtn) {
        disBtn.style.display = (codeExec && data?.code_exec_source !== "env_enabled") ? "inline-flex" : "none";
      }
      if (execHint) {
        const showConsent = isHarnessProv && !codeExec;
        execHint.style.display = showConsent ? "flex" : "none";
        const enBtn = document.getElementById("btnOnboardEnableExec");
        const noteEl = document.getElementById("onboardExecConsentNote");
        if (enBtn) {
          const lockedOff = data?.code_exec_source === "env_disabled";
          enBtn.disabled = lockedOff;
          if (noteEl && lockedOff) {
            noteEl.textContent = "Locked OFF by host env ORBITSCAN_ALLOW_CAD_CODE_EXEC=0.";
          }
        }
      }
    }

    function setOnboardingStep(step) {
      onboardingStep = Math.max(1, Math.min(3, step));
      document.querySelectorAll(".onboard-step-pill").forEach(btn => {
        const n = Number(btn.dataset.obStep);
        const isAct = n === onboardingStep;
        btn.classList.toggle("active", isAct);
        btn.classList.toggle("done", n < onboardingStep);
        btn.setAttribute("aria-selected", isAct ? "true" : "false");
      });
      document.querySelectorAll(".onboard-pane").forEach(p => {
        p.classList.toggle("active", Number(p.dataset.obPane) === onboardingStep);
      });
      document.getElementById("btnOnboardBack").style.visibility = onboardingStep > 1 ? "visible" : "hidden";
      document.getElementById("btnOnboardNext").style.display = onboardingStep < 3 ? "inline-flex" : "none";
      document.getElementById("btnOnboardFinish").style.display = onboardingStep === 3 ? "inline-flex" : "none";
      if (onboardingStep === 2) {
        syncOnboardingStep2UI(true);
        refreshModelSurface("onboard");
      }
      if (onboardingStep === 3) {
        if (activeTransport === "wifi" || activeTransport === "mdns") {
          markWifiQrShown();
        }
        refreshSystemNetworkInfo();
      }
    }

    function openOnboardingModal(step = 1) {
      restoreScanMode();
      setOnboardingStep(step);
      openModal(onboardingModal, () => closeOnboardingModal(false));
      const body = onboardingModal.querySelector(".alerts-body");
      if (body) body.scrollTop = 0;
      document.getElementById("btnOnboardNext")?.focus();
    }

    function closeOnboardingModal(markDone = true) {
      closeModal(onboardingModal);
      if (markDone) {
        try { localStorage.setItem("orbitscan_onboarded_v1", "1"); } catch (_) {}
      }
    }

    function syncOnboardingPrepHint() {
      const hint = document.getElementById("obPrepModeHint");
      if (!hint) return;
      if (onboardingHwChoice === "handheld") {
        hint.textContent = "Handheld mode: no mat needed — shoot 24–48 overlapping angles around your part, then snap exact mm scale with 1 known dimension.";
      } else if (onboardingHwChoice === "xl_450") {
        hint.textContent = "AutoRig XL (450 mm): place part on the 3×3 tiled XL ArUco mat and verify arm homing without a phone mounted first.";
      } else if (onboardingHwChoice === "compact") {
        hint.textContent = "AutoRig Compact (202 mm): place part inside the Standard ArUco mat and verify motor direction without a phone mounted first.";
      } else {
        hint.textContent = "Manual Upgradeable Lazy Susan ($0): place your part on the printed Standard ArUco mat and spin by hand across 2–3 elevation angles.";
      }
    }

    document.getElementById("btnOpenOnboarding").addEventListener("click", () => openOnboardingModal(1));
    document.getElementById("btnOnboardSkip").addEventListener("click", () => closeOnboardingModal(true));
    document.getElementById("btnOnboardSkipAi")?.addEventListener("click", () => setOnboardingStep(3));
    onboardingModal.addEventListener("click", (e) => { if (e.target === onboardingModal) closeOnboardingModal(true); });
    document.querySelectorAll(".onboard-step-pill").forEach(btn => {
      btn.addEventListener("click", () => setOnboardingStep(Number(btn.dataset.obStep)));
    });
    document.getElementById("btnOnboardBack").addEventListener("click", () => setOnboardingStep(onboardingStep - 1));
    document.getElementById("onboardAiProvider")?.addEventListener("change", () => {
      cadConnectorFormDirty = true;
      clearTypedKey("onboard");
      resetModelSurfaceLoad("onboard");
      syncOnboardingStep2UI(false);
      refreshModelSurface("onboard");
    });
    ["input", "change"].forEach(type => {
      document.getElementById("onboardAiModel")?.addEventListener(type, () => {
        cadConnectorFormDirty = true;
        markActiveModelChip("onboard");
      });
    });
    initModelCombobox("onboard");
    document.getElementById("btnOnboardRefreshModels")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Refreshing…", () => refreshModelSurface("onboard", { force: true })));
    document.getElementById("onboardAiApiKey")?.addEventListener("input", () => {
      cadConnectorFormDirty = true;
    });
    document.getElementById("onboardCadAdapter")?.addEventListener("change", () => {
      cadConnectorFormDirty = true;
      syncOnboardingStep2UI(false);
    });
    document.getElementById("btnOnboardUseRecommended")?.addEventListener("click", async () => {
      const det = cadAgentStatus?.detected_local || {};
      const aiSel = document.getElementById("onboardAiProvider");
      const modelSel = document.getElementById("onboardAiModel");
      const cadSel = document.getElementById("onboardCadAdapter");
      cadConnectorFormDirty = true;
      const recProv = det.recommended_provider || "t3_code";
      if (aiSel && aiSel.value !== recProv) {
        clearTypedKey("onboard");
        resetModelSurfaceLoad("onboard");
      }
      if (aiSel) aiSel.value = recProv;
      if (cadSel) cadSel.value = det.recommended_cad_adapter || "solidcraft";
      syncOnboardingStep2UI(false);
      if (modelSel && det.recommended_model) {
        modelSel.value = det.recommended_model;
        markActiveModelChip("onboard");
      }
      document.getElementById("btnOnboardTestConn")?.click();
    });

    document.getElementById("btnOnboardNext").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Saving…", async () => {
      if (onboardingStep === 2) {
        const provider = document.getElementById("onboardAiProvider")?.value;
        const model = (document.getElementById("onboardAiModel")?.value || "").trim();
        const apiKey = typedCloudKey("onboard", provider);
        const adapter = document.getElementById("onboardCadAdapter")?.value;
        const nextStep = document.getElementById("onboardDefaultNextStep")?.value || "cad_agent";
        const reqRev = Boolean(document.getElementById("onboardRequireReview")?.checked ?? true);
        if (provider && adapter) {
          const cfgBody = { ai_provider: provider, cad_adapter: adapter };
          if (model) cfgBody.model = model;
          if (apiKey) cfgBody.api_key = apiKey;
          const problem = await postSettings("/api/cad-agent/config", cfgBody);
          if (problem) {
            const statusEl = document.getElementById("onboardTestStatus");
            statusEl.style.color = "#fca5a5";
            statusEl.textContent = `Not saved: ${problem.replace(/\.$/, "")}. Try again, or choose Skip for Later.`;
            showToast("AI & CAD settings were not saved", problem, "error", 7000);
            return;
          }
          clearTypedKey("onboard");
          await fetchCadAgentStatus();
        }
        await saveWorkflowPreferences({ default_next_step: nextStep, require_independent_review: reqRev });
      }
      setOnboardingStep(onboardingStep + 1);
    }));
    document.getElementById("btnOnboardFinish").addEventListener("click", () => {
      closeOnboardingModal(true);
      switchTab("scan");
      const msg = onboardingHwChoice === "handheld"
        ? "Shoot 24–48 overlapping angles on your iPhone, then build your STL in the background on your Mac."
        : "Capture your 360° orbit on the calibration mat, then build your calibrated millimeter STL.";
      showToast("Ready for Your First Scan", msg, "ok");
    });

    function chooseScanMode(choice) {
      onboardingHwChoice = choice;
      document.querySelectorAll(".onboard-hw-card").forEach(c => {
        const selected = c.dataset.hwChoice === choice;
        c.classList.toggle("selected", selected);
        c.setAttribute("aria-pressed", String(selected));
      });
      const matPreset = choice === "xl_450" ? "xl_450" : "standard";
      document.getElementById("newMatPreset").value = matPreset;
      syncMatDownloadLinks(matPreset);
      syncOnboardingPrepHint();
    }
    document.querySelectorAll(".onboard-hw-card").forEach(card => {
      card.addEventListener("click", () => {
        chooseScanMode(card.dataset.hwChoice);
        try { localStorage.setItem("orbitscan_scan_mode", onboardingHwChoice); } catch (_) {}
      });
    });
    /** Pick up the scan mode chosen on an earlier visit, or in another tab. */
    function restoreScanMode() {
      let saved = null;
      try { saved = localStorage.getItem("orbitscan_scan_mode"); } catch (_) {}
      const known = [...document.querySelectorAll(".onboard-hw-card")].some(c => c.dataset.hwChoice === saved);
      if (known && saved !== onboardingHwChoice) chooseScanMode(saved);
    }

    document.getElementById("onboardPrinterSelect").addEventListener("change", (e) => {
      activePrinterId = e.target.value;
      syncPrinterUI();
      checkPrinterFitForActivePart();
      saveDefaultPrinter(document.getElementById("btnOnboardSavePrinter"), false);
    });
    document.getElementById("btnOnboardSavePrinter").addEventListener("click", (e) => saveDefaultPrinter(e.currentTarget, false));

    document.getElementById("btnOnboardEnableExec")?.addEventListener("click", (e) => grantLocalAgentExecConsent(e.currentTarget));
    document.getElementById("btnOnboardDisableExec")?.addEventListener("click", (e) => revokeLocalAgentExecConsent(e.currentTarget));
    document.getElementById("btnOnboardTestConn").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Testing…", async () => {
      const provider = document.getElementById("onboardAiProvider").value;
      const model = (document.getElementById("onboardAiModel")?.value || "").trim();
      const apiKey = typedCloudKey("onboard", provider);
      const adapter = document.getElementById("onboardCadAdapter").value;
      const statusEl = document.getElementById("onboardTestStatus");
      statusEl.style.color = "var(--muted)";
      statusEl.textContent = "Testing AI & CAD connectivity…";
      try {
        const testBody = { ai_provider: provider, model: model || undefined, cad_adapter: adapter };
        if (apiKey) testBody.api_key = apiKey;
        const res = await fetch("/api/cad-agent/test-connection", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(testBody),
        });
        if (res.status === 403) {
          statusEl.style.color = "#fbbf24";
          statusEl.textContent = "Sign in with ORBITSCAN_API_TOKEN (or use localhost) to run live connection tests.";
          return;
        }
        const out = await res.json().catch(() => ({ ok: false }));
        if (!res.ok) {
          statusEl.style.color = "#fca5a5";
          statusEl.textContent = `Check failed: ${out.detail || `HTTP ${res.status}`}`;
          return;
        }
        const aiOk = Boolean(out.ai?.ok ?? out.ok);
        const cadOk = Boolean(out.cad?.ok ?? out.cad?.available);
        const compatOk = out.compatibility ? Boolean(out.compatibility.ok) : true;
        const aiTxt = out.ai?.message || (aiOk ? "AI Ready ✓" : "AI offline");
        const cadTxt = out.cad?.message || (cadOk ? "CAD Detected ✓" : "CAD unavailable");
        const compatSuffix = !compatOk && out.compatibility?.message ? ` · ⚠ ${out.compatibility.message}` : "";
        statusEl.style.color = (aiOk && cadOk && compatOk) ? "#34d399" : "#fbbf24";
        statusEl.textContent = `${aiOk ? "✓" : "✕"} ${aiTxt} · ${cadOk ? "✓" : "✕"} ${cadTxt}${compatSuffix}`;
        const testSlot = modelCacheKey(provider, { apiKey });
        if (mergeTestConnectionModels(provider, out.ai, testSlot)) syncOnboardingStep2UI(false);
        const cadProvSel = document.getElementById("cadAiProvider");
        if (cadProvSel.value !== provider) {
          clearTypedKey("cad");
          resetModelSurfaceLoad("cad");
          document.getElementById("cadAiBaseUrl").value = providerMeta(provider)?.default_base_url || "";
        }
        cadProvSel.value = provider;
        if (model) document.getElementById("cadAiModel").value = model;
        selectedCadAdapter = adapter;
        cadConnectorFormDirty = true;
        syncCadProviderFields(true);
        renderCadAdapters();
      } catch (err) {
        statusEl.style.color = "#fca5a5";
        statusEl.textContent = `Check failed: ${err.message}`;
      }
    }));

    // -----------------------------------------------------------------------
    // TAB 2: AI MESH -> CAD STUDIO (/api/cad-agent/*)
    // -----------------------------------------------------------------------

    function closeMcpModal() { closeModal(mcpConfigModal); }
    document.getElementById("btnCloseMcpModal").addEventListener("click", closeMcpModal);
    mcpConfigModal.addEventListener("click", (e) => { if (e.target === mcpConfigModal) closeMcpModal(); });

    function handleCadAgentForbidden(res) {
      if (res.status === 403) {
        showToast(
          "Loopback or API Token Required",
          "CAD-agent actions require localhost access or signing in with ORBITSCAN_API_TOKEN in Connections.",
          "warn",
          6500
        );
        return true;
      }
      return false;
    }

    function syncCadProviderFields(fromStatus = false) {
      const provId = document.getElementById("cadAiProvider").value;
      const isCloud = CLOUD_PROVIDERS.has(provId);
      const isLocal = LOCAL_PROVIDERS.has(provId);
      const isExt = provId === "external_agent";
      const isHarness = HARNESS_PROVIDERS.has(provId);

      document.getElementById("cadAiApiKeyRow").style.display = isCloud ? "flex" : "none";
      document.getElementById("cadAiBaseUrlRow").style.display = (isExt || isHarness) ? "none" : "flex";

      const badge = document.getElementById("cadAiKindBadge");
      badge.className = "badge " + (isLocal || isHarness ? "b-pass" : isExt ? "b-b" : "b-a");
      badge.textContent = isHarness ? "Local CLI Agent" : isLocal ? "Local · Private" : isExt ? "External MCP Bridge" : "Cloud API";

      const baseUrlInput = document.getElementById("cadAiBaseUrl");
      if (baseUrlInput) {
        const isGemini = provId === "google_gemini";
        baseUrlInput.readOnly = isGemini;
        baseUrlInput.title = isGemini ? "Pinned to official Google Gemini API (generativelanguage.googleapis.com/v1beta)" : "";
      }
      const provMeta = providerMeta(provId);
      if (["ollama", "lmstudio", "opencode"].includes(provId) && !cachedLocalModels) {
        ensureLocalModelsLoaded(false).then((loaded) => { if (loaded) syncCadProviderFields(true); });
      }
      if (provMeta && !fromStatus) {
        document.getElementById("cadAiBaseUrl").value = provMeta.default_base_url || "";
        document.getElementById("cadAiModel").value = defaultModelFor(provId);
      }
      renderModelSurface("cad");
      syncCadRunExecNotice();
    }
    document.getElementById("cadAiProvider").addEventListener("change", () => {
      cadConnectorFormDirty = true;
      clearTypedKey("cad");
      resetModelSurfaceLoad("cad");
      syncCadProviderFields(false);
      refreshModelSurface("cad");
      renderCadAdapters();
      const resEl = document.getElementById("cadTestResult");
      if (resEl) resEl.textContent = "";
    });
    ["cadAiModel", "cadAiBaseUrl", "cadAiApiKey", "cadMcpUrl"].forEach(id => {
      document.getElementById(id)?.addEventListener("input", () => { cadConnectorFormDirty = true; });
    });
    initModelCombobox("cad");
    initModelCombobox("stage");
    ["input", "change"].forEach(type => {
      document.getElementById("cadAiModel")?.addEventListener(type, () => markActiveModelChip("cad"));
      document.getElementById("cadAiApiKey")?.addEventListener(type, noteKeyOrigin);
      document.getElementById("cadAiBaseUrl")?.addEventListener(type, () => {
        if (guardKeyForBaseUrl()) renderModelSurface("cad");
      });
    });

    function getSelectedCadAdapterObj() {
      return (cadAgentStatus?.cad_adapters || []).find(a => a.id === selectedCadAdapter) || null;
    }

    function adapterSupportsMcpUrl(adapterObj) {
      const k = String(adapterObj?.kind || "").toLowerCase();
      return k === "mcp" || k === "hybrid";
    }

    function syncCadAdapterMcpUrlField(adapterObj, hydrateFromConfig = false) {
      const row = document.getElementById("cadMcpUrlRow");
      const inp = document.getElementById("cadMcpUrl");
      if (!row || !inp) return;
      const show = adapterSupportsMcpUrl(adapterObj);
      row.style.display = show ? "flex" : "none";
      if (!show) return;
      inp.placeholder = adapterObj?.default_mcp?.url || "Optional HTTP MCP URL (e.g. http://127.0.0.1:8765/mcp)";
      if (hydrateFromConfig) {
        inp.value = cadAgentStatus?.config?.cad_settings?.mcp_url || "";
      }
    }

    function updateCadAdapterNote(adapterObj) {
      const titleEl = document.getElementById("cadAdapterNoteTitle");
      const bodyEl = document.getElementById("cadAdapterNoteBody");
      const badgeEl = document.getElementById("cadSelectedAdapterBadge");
      if (!adapterObj) return;
      const rawName = String(adapterObj.name || adapterObj.id);
      const kindUpper = String(adapterObj.kind || "mcp").toUpperCase();
      badgeEl.textContent = rawName;
      titleEl.textContent = rawName.toUpperCase().includes(`(${kindUpper})`) ? rawName : `${rawName} (${kindUpper})`;
      let note = adapterObj.description || "";
      if (adapterObj.id === "custom_mcp" || adapterObj.id === "custom_cli") {
        note += " Configured via local environment variables / config file for security (executable paths are never accepted over HTTP).";
      } else if (adapterObj.id === "build123d" || adapterObj.id === "freecad") {
        note += " Model-written Python CAD execution is opt-in via ORBITSCAN_ALLOW_CAD_CODE_EXEC=1 in a stripped-env subprocess.";
      }
      if (adapterObj.detected_path) {
        note += ` Detected: ${adapterObj.detected_path}`;
      }
      bodyEl.textContent = note;
    }

    function renderCadAdapters() {
      const grid = document.getElementById("cadAdaptersGrid");
      const adapters = cadAgentStatus?.cad_adapters || [];
      if (!grid) return;
      if (!adapters.length) {
        grid.innerHTML = `<div style="font-size:12px;color:var(--muted);">No CAD adapters returned.</div>`;
        return;
      }
      const curProvId = document.getElementById("cadAiProvider")?.value || "";
      const curProvMeta = (cadAgentStatus?.providers || []).find(p => p.id === curProvId);
      const compatList = Array.isArray(curProvMeta?.compatible_adapters) ? curProvMeta.compatible_adapters : null;
      grid.innerHTML = "";
      adapters.forEach(ad => {
        const card = document.createElement("button");
        card.type = "button";
        const isCompat = !compatList || compatList.includes(ad.id);
        card.className = "cad-adapter-card" + (ad.id === selectedCadAdapter ? " selected" : "");
        if (!isCompat) card.style.opacity = "0.55";
        const isLocalCli = ad.kind === "cli" || ad.kind === "python";
        const availCls = !isCompat ? "b-warn" : (ad.available ? (isLocalCli ? "b-pass" : "b-a") : (ad.kind === "mcp" ? "b-a" : "b-muted"));
        const availTxt = !isCompat ? "Needs MCP Agent" : (ad.available ? (isLocalCli ? "Detected ✓" : "MCP Ready ✓") : (ad.kind === "mcp" ? "Setup Needed" : "Install / Path"));
        const cleanDesc = String(ad.description || "").replace(/`/g, "");
        card.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;gap:5px;width:100%;">
            <span style="font-weight:700;font-size:12.5px;color:var(--text);">${escHtml(ad.name || ad.id)}</span>
            <span class="badge ${availCls}" style="font-size:10px;flex-shrink:0;">${escHtml(availTxt)}</span>
          </div>
          <div style="font-size:11px;color:var(--muted);line-height:1.35;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">${escHtml(cleanDesc)}</div>
        `;
        card.addEventListener("click", () => {
          cadConnectorFormDirty = true;
          selectedCadAdapter = ad.id;
          const obSel = document.getElementById("onboardCadAdapter");
          if (obSel) obSel.value = ad.id;
          renderCadAdapters();
          updateCadAdapterNote(ad);
          const isSavedAdapter = ad.id === cadAgentStatus?.config?.cad_adapter;
          syncCadAdapterMcpUrlField(ad, isSavedAdapter);
          if (!isSavedAdapter) {
            const mcpInp = document.getElementById("cadMcpUrl");
            if (mcpInp) mcpInp.value = "";
          }
          const resEl = document.getElementById("cadTestResult");
          if (resEl) resEl.textContent = "";
        });
        grid.appendChild(card);
      });
      const selObj = adapters.find(a => a.id === selectedCadAdapter) || adapters[0];
      if (selObj) {
        updateCadAdapterNote(selObj);
        syncCadAdapterMcpUrlField(selObj, false);
      }
    }

    function formatExtentsMm(ext) {
      if (Array.isArray(ext) && ext.length >= 3) {
        return ext.slice(0, 3).map(n => Number(n).toFixed(1)).join(" × ");
      }
      if (ext && typeof ext === "object" && ext.x != null && ext.y != null && ext.z != null) {
        return [ext.x, ext.y, ext.z].map(n => Number(n).toFixed(1)).join(" × ");
      }
      return null;
    }

    function formatBedFitText(qa) {
      const fit = qa?.printer_fit || qa?.bed_fit;
      if (!fit) return "Check bed fit";
      const pname = fit.printer_name || fit.printer_id || "bed";
      if (fit.fits_flat) return `Fits ${pname} ✓`;
      if (fit.fits_diagonal || fit.fits) return `Fits ${pname} (${fit.recommended_rotation_deg || 45}°) ✓`;
      return `Multi-part print (split in slicer)`;
    }

    function renderCadStageTrack(stage, status, job = null) {
      const stageMap = {
        queued: 0, inspect: 0, analyzing: 0, analyzing_mesh: 0, slice: 0, features: 0,
        rebuild: 1, cad: 1, generating_cad: 1, executing_cad: 1, handoff: 1, handoff_ready: 1,
        audit: 2, compare: 2, qa: 2, deviation_audit: 2,
        review: 3, independent_review: 3,
        export: 4,
        done: 5, completed: 5, ready: 5,
      };
      const stageKey = String(stage || status || "").toLowerCase();
      const statusKey = String(status || "").toLowerCase();
      const isUsagePaused = typeof isCadUsageLimitPaused === "function"
        ? isCadUsageLimitPaused(job)
        : (statusKey === "paused" && String(job?.pause_reason || "").toLowerCase() === "usage_limit");
      const isPaused = statusKey === "paused" || isUsagePaused;
      const isWaitingAgent = !isPaused && (statusKey === "handoff_ready" || statusKey === "waiting_for_agent" || Boolean(job?.waiting_for_agent));
      const failGuidance = (!isPaused && statusKey === "failed" && job)
        ? (typeof resolveCadFailureGuidance === "function" ? resolveCadFailureGuidance(job) : null)
        : null;
      const isFailIterable = Boolean(
        !isPaused && statusKey === "failed" && (
          failGuidance?.can_iterate_cad === true
          || job?.failure_guidance?.can_iterate_cad === true
          || (job?.promoted === false && Boolean(job?.deviation))
        )
      );
      const isQaHeld = !isPaused && statusKey === "completed" && job && job.promoted === false && job.deviation;
      const prevStageKey = String(job?.usage_limit?.previous_stage || "").toLowerCase();
      const effectiveStageKey = isPaused && prevStageKey && stageMap[prevStageKey] !== undefined ? prevStageKey : stageKey;
      const curIdx = isWaitingAgent ? 1 : (stageMap[effectiveStageKey] ?? (isPaused ? 1 : -1));
      const isErr = !isPaused && !isFailIterable && ["error", "failed"].includes(statusKey);
      // R6 Blocker #3 & R7 Medium #3: Stage 4 (Indep. Review) and Stage 5 (Verified Export) MUST reflect real review/bundle verdicts
      // and NEVER stay spinning as "active" once a job is completed!
      const hasReviewMeta = job && (job.review_verdict !== undefined || job.review_passed !== undefined);
      const reviewPassed = hasReviewMeta ? Boolean(job.review_passed) : true;
      const hasBundleMeta = job && (job.verified_export !== undefined || job.bundle_verified !== undefined);
      const exportVerified = hasBundleMeta
        ? Boolean(job.verified_export ?? (job.promoted && job.bundle_verified && reviewPassed))
        : (job ? job.promoted !== false : true);
      const isCompleted = !isWaitingAgent && !isQaHeld && !isPaused && statusKey === "completed" && (stageKey === "done" || curIdx >= 5);
      const isPartialDone = !isPaused && statusKey === "done" && curIdx >= 0 && curIdx < 4;
      document.querySelectorAll("#cadStageTrack .cad-stage-node").forEach((node, idx) => {
        node.className = "cad-stage-node";
        if (isCompleted) {
          if (idx <= 2) {
            node.classList.add("done");
          } else if (idx === 3) {
            node.classList.add(reviewPassed ? "done" : "error");
          } else if (idx === 4) {
            node.classList.add(exportVerified ? "done" : "error");
          }
        } else if (isQaHeld) {
          if (idx < 2) node.classList.add("done");
          else if (idx === 2) node.classList.add("error");
        } else if (isFailIterable) {
          if (idx < 2) node.classList.add("done");
          else if (idx === 2) {
            node.classList.add("active");
            node.classList.add("paused");
          }
        } else if (isPaused) {
          const pausedIdx = Math.max(0, Math.min(4, curIdx));
          if (idx < pausedIdx) node.classList.add("done");
          else if (idx === pausedIdx) {
            node.classList.add("active");
            node.classList.add("paused");
          }
        } else if (isWaitingAgent) {
          if (idx === 0) node.classList.add("done");
          else if (idx === 1) node.classList.add("active");
        } else if (isErr && idx === Math.max(0, curIdx)) node.classList.add("error");
        else if (isPartialDone && idx <= curIdx) node.classList.add("done");
        else if (idx < curIdx) node.classList.add("done");
        else if (idx === curIdx) node.classList.add("active");
      });
    }

    function renderCadJobsList(jobs) {
      const listEl = document.getElementById("cadJobsList");
      const countEl = document.getElementById("cadRecentJobsCount");
      const arr = Array.isArray(jobs) ? jobs : [];
      if (countEl) countEl.textContent = String(arr.length);
      if (!listEl) return;
      if (!arr.length) {
        listEl.innerHTML = `<div style="font-size:12px;color:var(--muted);">No Mesh → CAD jobs yet.</div>`;
        return;
      }
      listEl.innerHTML = "";
      arr.slice(0, 10).forEach(j => {
        const row = document.createElement("button");
        row.type = "button";
        row.className = "ext-job-card" + (j.id === activeCadJobId ? " selected" : "");
        row.style.cssText = "width:100%;text-align:left;color:var(--text);";
        const isActiveProjectCad = Boolean(
          currentSession && currentSession.id === j.scan_id
          && currentSession?.cad_rebuild?.promoted !== false
          && currentSession?.cad_rebuild?.job_id === j.id
        );
        const statusExtra = isActiveProjectCad
          ? ` <span class="badge b-pass" style="font-size:9.5px;">${j.qa_overridden ? "Active · QA Override" : "Active CAD"}</span>`
          : (j.qa_overridden
            ? ` <span class="badge b-pass" style="font-size:9.5px;">QA Override</span>`
            : (j.promoted === false ? ` <span class="badge b-reject" style="font-size:9.5px;">QA Held</span>` : ""));
        row.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
            <span style="font-weight:700;font-size:12.5px;">${escHtml(j.part_name || j.scan_id || j.id)}</span>
            <span style="display:inline-flex;align-items:center;gap:4px;flex-wrap:wrap;"><span class="badge ${extStatusBadgeClass(j.status)}">${escHtml(j.status || "queued")}</span>${statusExtra}</span>
          </div>
          <div style="font-size:11px;color:var(--muted);">${escHtml(j.ai_provider || "")} · ${escHtml(j.cad_adapter || "")} · ${escHtml(j.stage || "")}</div>
        `;
        row.addEventListener("click", () => selectCadAgentJob(j.id));
        listEl.appendChild(row);
      });
    }

    // -----------------------------------------------------------------------
    // CAD HANDOFF CARD, RUN NOTICE & LIVE TELEMETRY: say plainly whether the agent is running,
    // and if not, why not and what to do
    // -----------------------------------------------------------------------
    function cadAgentName(provId) {
      return CAD_AGENT_NAMES[provId] || providerMeta(provId)?.name || provId || "AI Agent";
    }

    function cadExecLockedOff() {
      return cadAgentStatus?.code_exec_source === "env_disabled";
    }

    function cadHandoffReason(job) {
      return cadHandoffReasonCore(job, { codeExecEnabled: Boolean(cadAgentStatus?.code_exec_enabled) });
    }

    function isUnstartedCadJob(job) {
      return isUnstartedCadJobCore(job, {
        codeExecEnabled: Boolean(cadAgentStatus?.code_exec_enabled),
        stlUrl: job ? cadJobStlUrl(job) : null,
      });
    }

    function cadJobBadge(job) {
      return cadJobBadgeCore(job, { codeExecEnabled: Boolean(cadAgentStatus?.code_exec_enabled) });
    }

    function formatCadElapsed(sec) {
      const s = Math.max(0, Math.floor(Number(sec) || 0));
      return `Elapsed ${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
    }

    /** One line: alive · steps · files · tool · how fresh the last output is. */
    function cadLiveTelemetryText(t) {
      const parts = [];
      if (t.processAlive === true) parts.push("● Process alive");
      else if (t.processAlive === false) parts.push("○ Process not detected");
      if (Number(t.steps) > 0) parts.push(`${t.steps} step${Number(t.steps) === 1 ? "" : "s"}`);
      if (Number(t.files) > 0) parts.push(`${t.files} file${Number(t.files) === 1 ? "" : "s"}`);
      if (t.tool) parts.push(`Tool: ${t.tool}`);
      if (Number.isFinite(t.ageSeconds)) {
        const age = Math.max(0, Math.floor(t.ageSeconds));
        if (age >= CAD_STILL_RUNNING_AFTER_S) return ["Still running (thinking/tool)", ...parts, `last output ${age}s ago`].join(" · ");
        parts.push(`output ${age}s ago`);
      }
      return parts.join(" · ");
    }

    // One clock for the live banner: the server's numbers plus the seconds since they arrived
    let cadLiveTicker = null;
    let cadLiveClock = null;

    function stopCadLiveTicker() {
      if (cadLiveTicker) clearInterval(cadLiveTicker);
      cadLiveTicker = null;
      cadLiveClock = null;
    }

    function tickCadLive() {
      const c = cadLiveClock;
      if (!c) return;
      const since = (Date.now() - c.at) / 1000;
      const elapsedText = formatCadElapsed(c.elapsed + since);
      const elEl = document.getElementById("cadLiveElapsed");
      if (elEl) elEl.textContent = elapsedText;
      const ovEl = document.getElementById("cadOverlayRevElapsed");
      if (ovEl && ovEl.style.display !== "none") ovEl.textContent = elapsedText;
      const telEl = document.getElementById("cadLiveTelemetry");
      if (telEl) {
        const text = c.live ? cadLiveTelemetryText({ ...c.telemetry, ageSeconds: c.age == null ? NaN : c.age + since }) : "";
        telEl.textContent = text;
        telEl.hidden = !text;
      }
    }

    /** Unified Calm Next-Action Card renderer (§3) — single mutually exclusive card driven by `job.ui_state` + `capabilities`. */
    function renderCadLiveBanner(job) {
      renderCadActionCard(job);
    }

    /** The job's own mcp.json (same-origin only), or the current config if the job has none. */
    async function copyJobMcpJson(job) {
      try {
        const art = (Array.isArray(job.artifacts) ? job.artifacts : []).find(a => String(a?.name || "") === "mcp.json");
        const artUrl = typeof art?.url === "string" && art.url.startsWith("/api/") ? art.url : "";
        let text = "";
        if (artUrl) {
          const res = await fetch(artUrl);
          if (res.ok) text = await res.text();
        }
        if (!text) {
          const res = await fetch(`/api/cad-agent/mcp-config?cad_adapter=${encodeURIComponent(job.cad_adapter || selectedCadAdapter || "")}`);
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const data = await res.json();
          text = data.mcp_json_text || JSON.stringify(data.mcp_json || {}, null, 2);
        }
        return copyTextToClipboard(text, "Copied mcp.json", "Add it to your MCP agent's settings, then ask it to pick up this job.");
      } catch (err) {
        showToast("Couldn't load mcp.json", err.message, "error");
        return false;
      }
    }

    /** Start a new run (never "continue") after local runs were allowed. */
    async function allowExecAndRunNow(btn) {
      const alreadyOn = Boolean(cadAgentStatus?.code_exec_enabled);
      const granted = alreadyOn || await grantLocalAgentExecConsent(btn);
      if (!granted) return false;
      cadContinuationMode = "fresh";
      cadContinuationUserPicked = true;
      syncCadContinuationBar();
      document.getElementById("btnRunCadAgent")?.click();
      return true;
    }

    /** Before running: say that a local CLI agent won't start until local runs are allowed. */
    function syncCadRunExecNotice() {
      const box = document.getElementById("cadRunExecNotice");
      if (!box) return;
      const provId = document.getElementById("cadAiProvider")?.value || "";
      const show = LOCAL_AGENT_PROVIDERS.has(provId) && !cadAgentStatus?.code_exec_enabled;
      box.hidden = !show;
      const offHint = document.getElementById("cadExecModeHint");
      if (offHint && cadAgentStatus && !cadAgentStatus.code_exec_enabled) offHint.style.display = show ? "none" : "block";
      if (!show) return;
      const name = cadAgentName(provId);
      document.getElementById("cadRunExecNoticeText").textContent =
        `${name} won't start yet: local agent runs are off, so ✨ AI Mesh → CAD will only prepare a handoff bundle `
        + `(mcp.json, photos and instructions) without launching ${name}. Allow local runs to have it build the CAD here.`;
      const btn = document.getElementById("btnRunExecConsent");
      const locked = cadExecLockedOff();
      if (btn) btn.disabled = locked;
      const noteEl = document.getElementById("cadRunExecNoticeNote");
      if (noteEl) {
        noteEl.textContent = locked ? "Locked off on this Mac by ORBITSCAN_ALLOW_CAD_CODE_EXEC=0." : "";
        noteEl.hidden = !locked;
      }
    }

    function runnableResumeProviders() {
      const fromStatus = Array.isArray(cadAgentStatus?.providers)
        ? cadAgentStatus.providers.filter(p => p && p.id && p.id !== "external_agent")
        : [];
      if (fromStatus.length) {
        return fromStatus.map(p => ({ id: String(p.id), name: String(p.name || cadAgentName(p.id)) }));
      }
      const sel = document.getElementById("cadAiProvider");
      const fromSelect = sel && typeof sel.querySelectorAll === "function"
        ? Array.from(sel.querySelectorAll("option"))
            .filter(o => o.value && o.value !== "external_agent")
            .map(o => ({ id: String(o.value), name: String(o.textContent || o.value).trim() }))
        : [];
      return fromSelect.length ? fromSelect : CAD_RESUME_FALLBACK_PROVIDERS;
    }

    const usageLimitResumeSwitcher = createResumeSwitcher({
      providerId: "cadResumeProvider",
      modelId: "cadResumeModel",
      chipsId: "cadResumeModelChips",
      noteId: "cadResumeNote",
      execNoteId: "cadResumeExecNote",
      errorId: "cadResumeError",
      submitBtnId: "btnCadResumeContinue",
      getProviders: runnableResumeProviders,
      getAgentStatus: () => cadAgentStatus,
      getAgentName: cadAgentName,
      providerNeedsKeyFn: providerNeedsKey,
      modelChoicesForFn: modelChoicesFor,
      fetchProviderModelsFn: fetchProviderModels,
      fetcher: (...args) => projectFetch(...args),
      onForbidden: handleCadAgentForbidden,
      onResumed: (out, { job }) => {
        const nextJobId = out.job_id || out.job?.id || job.id;
        if (out.job) renderCadJobDetail(out.job);
        fetchCadAgentStatus(false);
        pollCadAgentJob(nextJobId);
      },
      toastFn: showToast,
      withButtonBusyFn: withButtonBusy,
    });
    usageLimitResumeSwitcher.bindEvents();

    function _cadJobHasPngRender(job) {
      if (!job || typeof job !== "object") return false;
      const arts = Array.isArray(job.artifacts) ? job.artifacts : [];
      return arts.some(a => String(a?.name || "").toLowerCase().endsWith(".png"))
        || Boolean(job.analysis?.comparison_png_url);
    }

    function openCadFailureRefineNotes(guidance, mode) {
      const targetMode = mode === "fresh" ? "fresh" : "continue";
      if (typeof setCadContinuationMode === "function") {
        setCadContinuationMode(targetMode, { userPicked: true });
      }
      const drawer = document.getElementById("cadContextDrawer");
      if (drawer) drawer.open = true;
      if (typeof cadNotesHoldProject !== "undefined" && cadNotesHoldProject) {
        focusCadNotes(guidance?.prefill_note || "");
        return;
      }
      const notesEl = document.getElementById("cadNotes");
      if (notesEl) {
        if (!notesEl.value.trim() && guidance?.prefill_note) {
          notesEl.value = guidance.prefill_note;
        }
        if (typeof notesEl.scrollIntoView === "function") notesEl.scrollIntoView({ behavior: "smooth", block: "center" });
        if (typeof notesEl.focus === "function") notesEl.focus();
      }
    }

    function openCadFailureAnnotate(job, guidance) {
      if (_cadJobHasPngRender(job) && typeof openCadAnnotateModal === "function") {
        openCadAnnotateModal(job, {
          preferredImage: "cad_vs_scan_views.png",
          prefillNotes: guidance?.prefill_note || "",
        });
        return;
      }
      openCadFailureRefineNotes(guidance, "continue");
    }

    function openCadConnectSettings() {
      const drawer = document.getElementById("cadConnectorsDrawer");
      if (drawer) {
        drawer.dataset.userToggled = "1";
        drawer.open = true;
        if (typeof drawer.scrollIntoView === "function") {
          drawer.scrollIntoView({ behavior: "smooth", block: "center" });
        }
      }
      const keyEl = document.getElementById("cadAiApiKey");
      const keyRow = document.getElementById("cadAiApiKeyRow");
      const keyVisible = Boolean(
        keyEl
        && !keyEl.disabled
        && (!keyRow || keyRow.style.display !== "none")
        && keyEl.offsetParent !== null
      );
      const focusTarget = keyVisible
        ? keyEl
        : (document.getElementById("s3AiProviderSelect") || keyEl);
      if (focusTarget && typeof focusTarget.focus === "function") {
        focusTarget.focus();
      }
    }

    async function persistStage2AiSelection({ saveGlobal = true } = {}) {
      const provEl = document.getElementById("cadAiProvider");
      const modelEl = document.getElementById("cadAiModel");
      const aiProvider = String(provEl?.value || "").trim();
      const model = String(modelEl?.value || "").trim();
      if (!aiProvider) return;
      if (currentSession?.id) {
        await persistAutopilotSettings({
          cad_ai_provider: aiProvider,
          cad_model: model,
        });
      }
      if (!saveGlobal) return;
      const isCloud = CLOUD_PROVIDERS.has(aiProvider);
      const savedProv = String(cadAgentStatus?.config?.ai_provider || "").trim();
      const hasSavedActiveKey = savedProv === aiProvider && Boolean(cadAgentStatus?.config?.api_key_configured);
      if (isCloud && !hasSavedActiveKey) {
        const dr = document.getElementById("cadConnectorsDrawer");
        if (dr && !dr.open) dr.open = true;
        return;
      }
      try {
        const res = await fetch("/api/cad-agent/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ai_provider: aiProvider,
            model,
            cad_adapter: selectedCadAdapter,
          }),
        });
        if (!res.ok) return;
        const savedStatus = await res.json().catch(() => null);
        if (savedStatus?.config && typeof savedStatus.config === "object") {
          cadAgentStatus = savedStatus;
        }
        const curProvNow = String(document.getElementById("cadAiProvider")?.value || "").trim();
        const curModelNow = String(document.getElementById("cadAiModel")?.value || "").trim();
        if (curProvNow === aiProvider && curModelNow === model) {
          cadConnectorFormDirty = false;
        }
        await fetchCadAgentStatus(false);
      } catch (_) {}
    }

    async function restartCadJobWithCurrentSettings(job = activeCadJobObj, btnEl = null) {
      const s3Prov = document.getElementById("s3AiProviderSelect");
      const s3Model = document.getElementById("s3AiModelInput");
      const cadProv = document.getElementById("cadAiProvider");
      const cadModel = document.getElementById("cadAiModel");
      if (s3Prov?.value && cadProv && cadProv.value !== s3Prov.value) {
        cadProv.value = s3Prov.value;
        cadProv.dispatchEvent(new Event("change"));
      }
      if (s3Model && cadModel && s3Model.value.trim()) {
        cadModel.value = s3Model.value.trim();
      }
      const runRestart = async () => {
        await persistStage2AiSelection({ saveGlobal: true });
        cadContinuationMode = "fresh";
        cadContinuationClearedJobId = job?.id || null;
        cadContinuationUserPicked = true;
        syncCadContinuationBar();
        document.getElementById("btnRunCadAgent")?.click();
      };
      if (btnEl) {
        await withButtonBusy(btnEl, "Restarting…", runRestart);
      } else {
        await runRestart();
      }
    }

    async function handleCadNextAction(actionId, job) {
      if (!job) return;
      const guidance = resolveCadFailureGuidance(job, { hasDraftStl: Boolean(cadJobStlUrl(job)) });
      if (actionId === "cancel" || actionId === "stop") {
        try {
          const res = await projectFetch(`/api/cad-agent/jobs/${encodeURIComponent(job.id)}/cancel`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({}),
          });
          if (handleCadAgentForbidden(res)) return;
          if (res.ok) {
            const out = await res.json().catch(() => ({}));
            if (out.job) renderCadJobDetail(out.job);
            showToast("CAD rebuild stopped", "Your scan and workspace are preserved.", "warn");
            selectCadAgentJob(job.id);
          } else {
            const err = await res.json().catch(() => ({ detail: res.statusText }));
            showToast("Could not stop rebuild", err.detail || `HTTP ${res.status}`, "error");
          }
        } catch (err) {
          showToast("Could not stop rebuild", err?.message || "Network error", "error");
        }
      } else if (actionId === "allow_exec") {
        await allowExecAndRunNow(null);
      } else if (actionId === "run_mcp") {
        await copyJobMcpJson(job);
      } else if (actionId === "retry_later") {
        showToast("Paused safely", "Your job workspace is saved — resume whenever you're ready.", "info");
      } else if (actionId === "refine_missed" || actionId === "request_changes") {
        openCadFailureAnnotate(job, guidance);
      } else if (actionId === "print_raw_scan") {
        printCurrentModel({ version: "scan" });
      } else if (actionId === "start_new" || actionId === "retry") {
        await restartCadJobWithCurrentSettings(job);
      } else if (actionId === "open_setup") {
        openCadConnectSettings();
      } else if (actionId === "open_slicer") {
        const cadUrl = job?.rebuilt_stl_url || currentSession?.cad_rebuild?.stl_url || undefined;
        printCurrentModel({
          version: currentSession?.cad_rebuild?.promoted !== false && cadUrl ? "cad" : undefined,
          fallbackUrl: cadUrl,
        });
      } else if (actionId === "download_step") {
        const arts = Array.isArray(job.artifacts) ? job.artifacts : [];
        const step = arts.find(a => /\.(step|3mf|stl)$/i.test(String(a?.name || "")));
        if (step?.url) clickHiddenLink(step.url, step.name);
        else printCurrentModel({ fallbackUrl: job?.rebuilt_stl_url || undefined });
      } else if (actionId === "reply_in_chat") {
        agentChatRef?.focusComposer?.();
      } else if (actionId === "refresh") {
        selectCadAgentJob(job.id);
      }
    }

    /** Single mutually exclusive Calm Next-Action Card (§3). */
    function renderCadActionCard(job) {
      const wrap = document.getElementById("cadActionCardWrap");
      const card = document.getElementById("cadNextActionCard");
      const resumeSlot = document.getElementById("cadNextActionResumeSlot");
      if (!wrap || !card) return;
      if (!job) {
        wrap.hidden = true;
        card.hidden = true;
        if (resumeSlot) resumeSlot.hidden = true;
        usageLimitResumeSwitcher.reset();
        return;
      }
      const cadDimsText = formatExtentsMm(job.printability?.extents_mm);
      const spec = renderCadNextActionCard(card, job, {
        resumeSlotEl: resumeSlot,
        codeExecEnabled: Boolean(cadAgentStatus?.code_exec_enabled),
        codeExecSource: String(cadAgentStatus?.code_exec_source || ""),
        hasRawScan: Boolean(currentSession && currentSession.id === job.scan_id),
        extentsText: cadDimsText ? `${cadDimsText} mm` : "",
        onAction: handleCadNextAction,
      });
      wrap.hidden = false;
      if (spec?.showResumeSwitcher) {
        const ul = job.usage_limit && typeof job.usage_limit === "object" ? job.usage_limit : {};
        usageLimitResumeSwitcher.configure(job, {
          exhaustedProvider: String(ul.provider || job.ai_provider || "").trim(),
          exhaustedModel: String(ul.model || job.model || "").trim(),
          switchModel: true,
        });
      } else {
        usageLimitResumeSwitcher.reset();
      }
    }

    function renderCadHandoffCard(job) {
      renderCadActionCard(job);
      return "";
    }
    function renderCadUsageLimitCard() {}
    function renderCadFailureCard() {}

    function renderCadJobDetail(job) {
      if (!job) return;
      activeCadJobId = job.id;
      lastDisplayedCadJob = job;
      document.getElementById("cadActiveJobId").textContent = job.id || "Active";
      const badge = document.getElementById("cadJobStatusBadge");
      const stLower = String(job.status || "running").toLowerCase();
      const isWaitingAgent = stLower === "handoff_ready" || stLower === "waiting_for_agent" || Boolean(job.waiting_for_agent);
      const jobBadge = cadJobBadge(job);
      badge.className = "badge " + jobBadge.cls;
      badge.textContent = jobBadge.text;
      renderCadStageTrack(job.stage, job.status, job);

      const revNum = Number(job.revision_count || 0);
      const isRevisionInFlight = revNum > 0 && (stLower === "running" || stLower === "waiting_input");
      const isRevisionWaitingExternal = revNum > 0 && isWaitingAgent;
      const agentLabel = job.model
        ? `${cadAgentName(job.ai_provider)} (${job.model})`
        : cadAgentName(job.ai_provider);

      const vpRevBadge = document.getElementById("viewportRevisingBadge");
      if (vpRevBadge) {
        if (isRevisionInFlight && (!currentSession || currentSession.id === job.scan_id)) {
          vpRevBadge.style.display = "inline-flex";
          vpRevBadge.textContent = `⏳ Revising CAD (Rev #${revNum})…`;
        } else {
          vpRevBadge.style.display = "none";
        }
      }
      if (currentSession?.id === job.scan_id) syncCadViewportFromSession(currentSession);

      renderCadActionCard(job);
      syncCadManualPromoteBar(job);
      if (typeof refreshCadHeatmapAvailability === "function") refreshCadHeatmapAvailability(job);
      if (typeof syncCadScaleControls === "function") syncCadScaleControls(job);
      const formattedElapsed = cadLiveClock?.jobId === job.id ? formatCadElapsed(cadLiveClock.elapsed) : "Elapsed 00:00";
      const handoffCommand = "";

      activeCadJobObj = job;
      const sumEl = document.getElementById("cadAnalysisSummary");
      const cadDimsText = formatExtentsMm(job.printability?.extents_mm);
      const scanDimsText = formatExtentsMm(job.analysis?.inspection?.extents_mm);
      const dev = job.deviation;
      const qa = job.printability || job.analysis?.printability;
      const parts = [];
      if (cadDimsText) {
        parts.push(`CAD Extents: <b>${escHtml(cadDimsText)} mm</b>`);
      } else if (scanDimsText) {
        parts.push(`Scan Extents: <b>${escHtml(scanDimsText)} mm</b>`);
      }
      if (qa) {
        const fitTxt = formatBedFitText(qa);
        parts.push(`Printability: <b>${qa.watertight ? "Watertight ✓" : "Open mesh"}</b> · ${escHtml(fitTxt)}`);
      }
      if (dev && dev.p95_mm != null) {
        const medTxt = dev.cad_to_scan_median_mm != null ? `CAD→Scan med ${Number(dev.cad_to_scan_median_mm).toFixed(2)} mm · ` : "";
        parts.push(`Deviation: <b>${medTxt}P95 ${Number(dev.p95_mm).toFixed(2)} mm</b> (${escHtml(dev.grade || "checked")})`);
      }
      if (job.qa_overridden === true) {
        parts.push(`<span style="color:#34d399;"><b>Approved (QA Override)</b></span>`);
      }
      if (job.review_verdict && job.review_passed === false) {
        const revDetail = String(job.review_verdict).toLowerCase() === "stale"
          ? "stale (review covers different/older files)"
          : String(job.review_verdict);
        parts.push(`<span style="color:#fbbf24;">Review: <b>${escHtml(revDetail)}</b></span>`);
      }
      const blockingReasons = Array.isArray(job.bundle_blocking) ? job.bundle_blocking.filter(Boolean) : [];
      if (blockingReasons.length && !job.verified_export) {
        parts.push(`<span style="color:#fca5a5;">Export blocked: ${escHtml(blockingReasons.slice(0, 3).join(" · "))}</span>`);
      }
      const resumeCount = Number(job.resume_count || 0);
      if (resumeCount > 0) {
        const hist = Array.isArray(job.model_history) ? job.model_history : [];
        const prevModel = hist.length && hist[hist.length - 1]?.model ? ` · prev ${hist[hist.length - 1].model}` : "";
        parts.push(`<b>Resumed (${escHtml(String(resumeCount))}×)</b>${escHtml(prevModel)}`);
      }
      if (job.error && !isCadUsageLimitPaused(job) && stLower !== "failed") parts.push(`<span style="color:#fca5a5;">Error: ${escHtml(job.error)}</span>`);
      sumEl.innerHTML = parts.length
        ? parts.join(" &nbsp;·&nbsp; ")
        : `Job <b>${escHtml(job.part_name || job.scan_id || job.id)}</b> (${escHtml(job.ai_provider || "")} → ${escHtml(job.cad_adapter || "")}) · Stage: <b>${escHtml(job.stage || job.status || "running")}</b>`;
      if (typeof renderCadPerFaceAccuracy === "function") renderCadPerFaceAccuracy(job);
      agentChatRef?.syncFromCadJob?.(job);
      syncStudioShellState();

      // Keep legacy inline reply box hidden in unified Studio mode; Agent Chat is the single home for replies
      const replyBox = document.getElementById("cadReplyBox");
      if (replyBox) {
        replyBox.style.display = "none";
      }

      const t3Box = document.getElementById("cadT3DetailBox");
      if (t3Box) {
        const t3Command = job.t3_command && job.t3_command.trim() !== handoffCommand ? job.t3_command : "";
        if (t3Command || job.thread_link || job.thread_id) {
          t3Box.style.display = "flex";
          t3Box.innerHTML = "";
          const hdr = document.createElement("div");
          hdr.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;";
          const title = document.createElement("span");
          title.style.fontWeight = "700";
          title.textContent = job.thread_id ? `T3 Code Thread (${job.thread_id})` : "T3 Code Harness Command";
          hdr.appendChild(title);

          if (job.thread_link) {
            const safeLink = /^(https?|t3):\/\//i.test(String(job.thread_link).trim());
            if (safeLink) {
              const a = document.createElement("a");
              a.className = "link-btn sm primary";
              a.href = String(job.thread_link).trim();
              a.target = "_blank";
              a.rel = "noopener noreferrer";
              a.textContent = "Open T3 Thread ↗";
              hdr.appendChild(a);
            } else {
              const sp = document.createElement("code");
              sp.textContent = String(job.thread_link);
              hdr.appendChild(sp);
            }
          }
          t3Box.appendChild(hdr);

          if (t3Command) {
            const cmdRow = document.createElement("div");
            cmdRow.style.cssText = "display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:6px;";
            const codeEl = document.createElement("code");
            codeEl.className = "ext-code";
            codeEl.style.cssText = "flex:1;min-width:0;padding:8px 10px;font-size:11.5px;";
            codeEl.textContent = t3Command;
            const copyBtn = document.createElement("button");
            copyBtn.type = "button";
            copyBtn.className = "sm ghost";
            copyBtn.textContent = "Copy Cmd";
            copyBtn.addEventListener("click", async () => {
              try {
                await navigator.clipboard.writeText(t3Command);
                showToast("Copied T3 command", "", "ok");
              } catch (_) {}
            });
            cmdRow.appendChild(codeEl);
            cmdRow.appendChild(copyBtn);
            if (job.thread_link || job.thread_id) {
              const det = document.createElement("details");
              det.style.cssText = "font-size:11.5px;color:var(--muted);";
              const sm = document.createElement("summary");
              sm.style.cssText = "cursor:pointer;user-select:none;font-weight:600;";
              sm.textContent = "Show CLI Command";
              det.appendChild(sm);
              det.appendChild(cmdRow);
              t3Box.appendChild(det);
            } else {
              t3Box.appendChild(cmdRow);
            }
          }
        } else {
          t3Box.style.display = "none";
          t3Box.innerHTML = "";
        }
      }

      const compBox = document.getElementById("cadComparisonBox");
      const compTabs = document.getElementById("cadComparisonViewTabs");
      const compRevBadge = document.getElementById("cadComparisonRevBadge");
      const previewWrap = document.getElementById("cadPreviewWrap");
      const previewAnnotateBtn = document.getElementById("btnOpenAnnotateFromPreview");
      const artList = Array.isArray(job.artifacts) ? job.artifacts : [];
      if (compRevBadge) {
        if (isRevisionInFlight) {
          compRevBadge.style.display = "inline-flex";
          compRevBadge.className = "badge b-warn cad-rev-pulse-badge";
          compRevBadge.textContent = `⏳ Waiting for Rev #${revNum}…`;
        } else if (isRevisionWaitingExternal) {
          compRevBadge.style.display = "inline-flex";
          compRevBadge.className = "badge b-warn";
          compRevBadge.textContent = `⏳ Rev #${revNum} Waiting for External Agent`;
        } else if (revNum > 0) {
          compRevBadge.style.display = "inline-flex";
          compRevBadge.className = "badge b-pass";
          compRevBadge.textContent = `✓ Rev #${revNum} · Updated`;
        } else {
          compRevBadge.style.display = "none";
        }
      }
      if (previewAnnotateBtn) {
        previewAnnotateBtn.disabled = isRevisionInFlight;
        previewAnnotateBtn.textContent = isRevisionInFlight
          ? `⏳ Revising #${revNum}…`
          : "✏️ Annotate & Request Changes";
      }
      if (previewWrap) {
        const showRevOverlay = isRevisionInFlight || isRevisionWaitingExternal;
        previewWrap.classList.toggle("revising", showRevOverlay);
        if (showRevOverlay) {
          const ovTitle = document.getElementById("cadOverlayRevTitle");
          const ovSub = document.getElementById("cadOverlayRevSub");
          const ovNotes = document.getElementById("cadOverlayRevNotes");
          const ovEl = document.getElementById("cadOverlayRevElapsed");
          if (ovTitle) {
            ovTitle.textContent = isRevisionWaitingExternal
              ? `Waiting for External Agent to Apply Revision #${revNum}…`
              : `Waiting for Revision #${revNum} from ${agentLabel}…`;
          }
          if (ovSub) {
            ovSub.textContent = isRevisionWaitingExternal
              ? "Revision queued for your external MCP agent. Preview & 3D viewport will update automatically when submitted."
              : (job.latest_activity || "Recompiling updated CAD solid & renders — preview & 3D viewport will refresh automatically.");
          }
          if (ovNotes) {
            const reqTxt = String(job.last_change_request?.instructions || "").trim();
            if (reqTxt) {
              ovNotes.style.display = "block";
              ovNotes.textContent = `“${reqTxt.slice(0, 180)}${reqTxt.length > 180 ? "…" : ""}”`;
            } else {
              ovNotes.style.display = "none";
            }
          }
          if (ovEl) {
            ovEl.style.display = isRevisionWaitingExternal ? "none" : "inline-flex";
            ovEl.textContent = formattedElapsed;
          }
        }
      }

      // Build ordered clean comparison views: Rebuilt CAD first (crystal clear latest part), then CAD vs Scan Overlay, then Comparison Views
      const viewDefs = [
        { name: "rebuilt_cad_mm_corners.png", label: "Rebuilt CAD (8-Corner)" },
        { name: "rebuilt_cad_mm_views.png", label: revNum > 0 ? `Rebuilt CAD (Rev #${revNum})` : "Rebuilt CAD (4-View)" },
        { name: "cad_vs_scan_compare.png", label: "CAD vs Scan Compare" },
        { name: "cad_vs_scan_views.png", label: "CAD vs Scan Overlay" },
        { name: "comparison_views.png", label: "Comparison Views" },
        { name: "cad_corners.png", label: "CAD Corners" },
      ];
      const availableViews = [];
      for (const vd of viewDefs) {
        const found = artList.find(a => String(a.name || "").toLowerCase() === vd.name);
        if (found && found.url) {
          availableViews.push({ name: found.name, label: vd.label, url: found.url });
        }
      }
      if (!availableViews.length) {
        const fallbackArt = artList.find(a => String(a.name || "").toLowerCase().endsWith(".png") && !String(a.name || "").toLowerCase().startsWith("annotated_markup_") && !String(a.name || "").toLowerCase().includes("_indexed.png"))
          || artList.find(a => String(a.name || "").toLowerCase().endsWith(".png"));
        if (fallbackArt?.url) {
          availableViews.push({ name: fallbackArt.name, label: fallbackArt.name, url: fallbackArt.url });
        } else if (job.analysis?.comparison_png_url) {
          availableViews.push({ name: "comparison_views.png", label: "Comparison Views", url: job.analysis.comparison_png_url });
        }
      }

      const activeView = availableViews.find(v => v.name.toLowerCase() === String(selectedCadPreviewViewName || "").toLowerCase())
        || availableViews[0]
        || null;
      const pngUrl = activeView?.url || null;
      // A revision redraws its renders under the same URL, so the job's state decides when to load them again
      const renderState = [job.id, job.revision_count, job.status, job.stage].join(":");
      if (compTabs) {
        if (availableViews.length > 1) {
          compTabs.style.display = "flex";
          compTabs.innerHTML = "";
          availableViews.forEach(v => {
            const b = document.createElement("button");
            b.type = "button";
            b.className = "sm " + (activeView && v.name === activeView.name ? "primary" : "ghost");
            b.style.padding = "4px 10px";
            b.style.fontSize = "11.5px";
            b.textContent = v.label;
            b.addEventListener("click", () => {
              selectedCadPreviewViewName = v.name;
              setCadPreviewImage(v.url, v.label, renderState);
              compTabs.querySelectorAll("button").forEach(btn => {
                btn.className = "sm " + (btn === b ? "primary" : "ghost");
              });
            });
            compTabs.appendChild(b);
          });
        } else {
          compTabs.style.display = "none";
          compTabs.innerHTML = "";
        }
      }
      if (pngUrl) {
        setCadPreviewImage(pngUrl, activeView?.label || "Visual CAD Comparison", renderState);
        compBox.style.display = "flex";
      }

      const quickBox = document.getElementById("cadQuickActions");
      const rebuiltStlUrl = cadJobStlUrl(job);
      if (quickBox) {
        if (rebuiltStlUrl || pngUrl) {
          quickBox.style.display = "flex";
          quickBox.innerHTML = "";
          if (rebuiltStlUrl) {
            const viewBtn = document.createElement("button");
            viewBtn.type = "button";
            viewBtn.className = "sm primary";
            viewBtn.textContent = "👁 Preview Rebuilt CAD in 3D Viewport";
            viewBtn.disabled = isCadJobBusy(job); // its STL is moved away until the revision is done
            viewBtn.addEventListener("click", () => {
              viewerModelMode = "cad";
              if (activeTab !== "cad-agent") switchTab("cad-agent");
              syncCadViewportFromSession(currentSession, true);
              document.getElementById("cadViewportPanel").scrollIntoView({ behavior: "smooth", block: "nearest" });
              showToast("Loaded Rebuilt CAD", "Inspecting latest rebuilt millimeter CAD solid in the 3D Viewport.", "ok");
            });
            quickBox.appendChild(viewBtn);
          }
          if (pngUrl) {
            const annBtn = document.createElement("button");
            annBtn.type = "button";
            annBtn.className = "sm ghost";
            annBtn.disabled = isRevisionInFlight;
            annBtn.textContent = isRevisionInFlight ? `⏳ Revising #${revNum}…` : "✏️ Annotate & Request Changes";
            annBtn.addEventListener("click", () => openCadAnnotateModal(job));
            quickBox.appendChild(annBtn);
          }
          if (rebuiltStlUrl) {
            const extBtn = document.createElement("button");
            extBtn.type = "button";
            extBtn.className = "sm ghost";
            extBtn.textContent = "🚀 Send Rebuilt CAD to Extensions";
            extBtn.addEventListener("click", async () => {
              await refreshProject();
              switchTab("extensions");
              showToast("Rebuilt CAD Ready in Extensions", "Extensions & Pipelines will now run directly on your finished rebuilt_cad_mm.stl.", "ok");
            });
            quickBox.appendChild(extBtn);
          }
        } else {
          quickBox.style.display = "none";
          quickBox.innerHTML = "";
        }
      }

      const artBox = document.getElementById("cadArtifactLinks");
      const arts = Array.isArray(job.artifacts) ? [...job.artifacts] : [];
      if (job.handoff_md_url && !arts.some(a => a.url === job.handoff_md_url)) {
        arts.push({ name: "agent_handoff.md", url: job.handoff_md_url });
      }
      if (arts.length) {
        artBox.style.display = "flex";
        renderArtifactPreviewLinks(artBox, arts);
      } else {
        artBox.style.display = "none";
        artBox.replaceChildren();
      }

      const logEl = document.getElementById("cadJobLog");
      const logs = Array.isArray(job.log) ? job.log : [];
      logEl.textContent = logs.length ? logs.join("\n") : (job.error || "Waiting for job log…");
      logEl.scrollTop = logEl.scrollHeight;
      if (typeof syncCadContinuationBar === "function") syncCadContinuationBar(currentSession, job);
    }

    function stopCadAgentJobPoll() {
      if (cadJobPollTimer) {
        clearTimeout(cadJobPollTimer);
        cadJobPollTimer = null;
      }
    }

    function pollCadAgentJob(jobId, delayMs = 1500) {
      if (!jobId) return;
      stopCadAgentJobPoll();
      cadJobPollTimer = setTimeout(() => selectCadAgentJob(jobId), delayMs);
    }

    async function selectCadAgentJob(jobId) {
      if (!jobId) return;
      stopCadAgentJobPoll();
      try {
        const res = await projectFetch(`/api/cad-agent/jobs/${encodeURIComponent(jobId)}`);
        if (!res.ok) return;
        const job = await res.json();
        const prevStatus = lastDisplayedCadJob?.id === job.id ? String(lastDisplayedCadJob.status || "").toLowerCase() : null;
        const prevUsagePaused = lastDisplayedCadJob?.id === job.id && isCadUsageLimitPaused(lastDisplayedCadJob);
        const prevRev = lastDisplayedCadJob?.id === job.id ? Number(lastDisplayedCadJob.revision_count || 0) : null;
        const st = String(job.status || "").toLowerCase();
        const curRev = Number(job.revision_count || 0);
        const nowUsagePaused = isCadUsageLimitPaused(job);
        const justFinished = st === "completed" && (
          (prevStatus && ["running", "waiting_input", "handoff_ready"].includes(prevStatus))
          || (prevRev !== null && curRev !== prevRev)
        );
        const justUsagePaused = nowUsagePaused && !prevUsagePaused
          && Boolean(prevStatus && ["running", "waiting_input", "handoff_ready", "waiting_for_agent"].includes(prevStatus));
        if (justFinished) {
          // Automatically focus the clean latest Rebuilt CAD view when a build or revision finishes
          selectedCadPreviewViewName = null;
        }
        renderCadJobDetail(job);
        if (st === "paused" || nowUsagePaused) {
          stopCadAgentJobPoll();
          if (justUsagePaused) {
            fetchCadAgentStatus(false);
            showToast(
              "Usage limit reached",
              "Select another model to seamlessly continue from your saved workspace.",
              "warn",
              8000
            );
          }
        } else if (st === "running" || st === "waiting_input") {
          const wsOpen = studioWs?.readyState === WebSocket.OPEN;
          const delayMs = wsOpen ? CAD_DISCONNECTED_FALLBACK_POLL_MS : 1500;
          cadJobPollTimer = setTimeout(() => selectCadAgentJob(jobId), delayMs);
        } else if (st === "handoff_ready" || st === "waiting_for_agent") {
          const wsOpen = studioWs?.readyState === WebSocket.OPEN;
          const delayMs = wsOpen ? CAD_DISCONNECTED_FALLBACK_POLL_MS : 3000;
          cadJobPollTimer = setTimeout(() => selectCadAgentJob(jobId), delayMs);
        } else if (justFinished || (prevStatus && ["running", "waiting_input", "handoff_ready", "waiting_for_agent"].includes(prevStatus) && st !== prevStatus)) {
          // Only refresh status once on terminal transition, NEVER repeatedly overwrite dirty form inputs!
          fetchCadAgentStatus(false);
          if (justFinished && job.scan_id) {
            viewerModelMode = "cad";
            await refreshProject();
            syncCadViewportFromSession(currentSession, true);
          }
        }
      } catch (_) {}
    }

    async function fetchCadAgentStatus(forceHydrate = false) {
      const chip = document.getElementById("cadAgentStatusChip");
      const pill = document.getElementById("cadAgentTabPill");
      try {
        const res = await projectFetch(`/api/cad-agent/status?scan_id=${encodeURIComponent(currentSession?.id || "")}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        cadAgentStatus = data;
        const cfg = data.config || {};
        // R3 Item 2: Never wipe unsaved provider/model/adapter edits while the user is editing!
        const shouldHydrateForm = forceHydrate || !cadConnectorFormDirty;
        if (shouldHydrateForm) {
          if (cfg.ai_provider) {
            const cadProv = document.getElementById("cadAiProvider");
            if (cadProv.value !== cfg.ai_provider) clearTypedKey("cad");
            cadProv.value = cfg.ai_provider;
            const obProv = document.getElementById("onboardAiProvider");
            if (obProv && obProv.value !== cfg.ai_provider) clearTypedKey("onboard");
            if (obProv) obProv.value = cfg.ai_provider;
          }
          if (cfg.model) document.getElementById("cadAiModel").value = cfg.model;
          if (cfg.base_url !== undefined) {
            document.getElementById("cadAiBaseUrl").value = cfg.base_url || "";
            guardKeyForBaseUrl();
          }
          if (cfg.cad_adapter) {
            selectedCadAdapter = cfg.cad_adapter;
            const obCad = document.getElementById("onboardCadAdapter");
            if (obCad) obCad.value = cfg.cad_adapter;
          }
          if (forceHydrate) cadConnectorFormDirty = false;
        }

        const keyHint = document.getElementById("cadAiKeyHint");
        if (keyHint) {
          keyHint.className = "badge " + (cfg.api_key_configured ? "b-pass" : "b-muted");
          keyHint.textContent = cfg.api_key_configured ? `Key saved (${cfg.api_key_hint || "••••"})` : "Not set";
        }
        const skillBadge = document.getElementById("cadAgentSkillBadge");
        if (skillBadge) {
          skillBadge.className = "badge " + (data.skill_available ? "b-pass" : "b-muted");
          skillBadge.textContent = data.skill_available ? "Skill Ready ✓" : (data.skill_path || "skills/mesh-to-cad/SKILL.md");
        }
        const execHint = document.getElementById("cadExecModeHint");
        if (execHint) {
          execHint.style.display = "block";
          if (data.code_exec_enabled) {
            if (data.code_exec_source === "env_enabled") {
              execHint.innerHTML = `<span style="color:var(--green);font-weight:700;">⚡ Local Agent &amp; CAD execution enabled</span> <span style="color:var(--muted);">(via host env <code>ORBITSCAN_ALLOW_CAD_CODE_EXEC=1</code>)</span> — clicking <b>AI Mesh → CAD</b> launches and streams the live agent end-to-end.`;
            } else {
              execHint.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;"><span><span style="color:var(--green);font-weight:700;">⚡ Local Agent &amp; CAD execution enabled</span> — clicking <b>AI Mesh → CAD</b> launches and streams the live agent end-to-end.</span><button type="button" id="btnCadDisableExecConsent" class="sm ghost">Disable Local Execution</button></div>`;
              document.getElementById("btnCadDisableExecConsent")?.addEventListener("click", (ev) => revokeLocalAgentExecConsent(ev.currentTarget));
            }
          } else if (data.code_exec_source === "env_disabled") {
            execHint.innerHTML = `<span style="color:var(--muted);">🔒 Local execution is locked OFF by host env <code>ORBITSCAN_ALLOW_CAD_CODE_EXEC=0</code>. Handoff bundles will wait for an external MCP agent.</span>`;
          } else {
            execHint.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;"><span style="color:var(--muted);">📋 Local agent execution is OFF by default (jobs wait for an external agent).</span><button type="button" id="btnCadEnableExecConsent" class="sm emerald">✓ Allow Local Agent Runs</button></div>`;
            document.getElementById("btnCadEnableExecConsent")?.addEventListener("click", (ev) => grantLocalAgentExecConsent(ev.currentTarget));
          }
        }
        if (chip) {
          chip.className = "status-chip ok";
          chip.innerHTML = `<span class="dot-sm"></span>${escHtml(cfg.ai_provider || "ollama")} · ${escHtml(cfg.model || "")} → ${escHtml(cfg.cad_adapter || "solidcraft")}`;
        }
        if (pill) pill.textContent = cfg.cad_adapter || "AI";
        const connSummary = document.getElementById("cadConnectorSummaryPill");
        if (connSummary) {
          const friendlyM = formatModelLabel(cfg.model);
          connSummary.className = "badge " + (data.configured ? "b-pass" : "b-warn");
          connSummary.textContent = data.configured
            ? `Saved: ${cfg.ai_provider} (${friendlyM}) → ${cfg.cad_adapter}`
            : `Not configured yet — pick your AI & CAD software below`;
        }
        const connDrawer = document.getElementById("cadConnectorsDrawer");
        if (connDrawer && !connDrawer.dataset.userToggled) {
          // The unified studio shows a "Set up" button instead of opening the whole form by itself
          connDrawer.open = !data.configured && !document.body?.dataset?.studioStage;
        }

        syncCadProviderFields(true);
        renderCadAdapters();
        renderAiRigConsentCard(data);
        if (currentSession) renderAutopilotUI(currentSession);
        if (preflightModalRef) preflightModalRef.refresh();
        if (currentSession?.id) fetchActiveVisionStatus(currentSession.id);
        if (typeof renderAutoFallbackAllowlist === "function") renderAutoFallbackAllowlist(data);
        if (lastDisplayedCadJob) renderCadActionCard(lastDisplayedCadJob); // consent may have changed
        if (shouldHydrateForm) {
          syncCadAdapterMcpUrlField(getSelectedCadAdapterObj(), true);
        }
        renderCadJobsList(data.recent_jobs || []);
        if (onboardingModal?.classList.contains("show") && onboardingStep === 2) {
          syncOnboardingStep2UI(shouldHydrateForm);
          refreshModelSurface("onboard");
        }
        // Show this project's running job, or its newest one
        const ownJobs = (Array.isArray(data.recent_jobs) ? data.recent_jobs : [])
          .filter(j => currentSession?.id && j.scan_id === currentSession.id);
        if (!activeCadJobId && ownJobs.length) {
          const liveJob = ownJobs.find(j => ["running", "waiting_input"].includes(String(j.status || "").toLowerCase()));
          const targetJob = liveJob || ownJobs[0];
          if (targetJob && targetJob.id) selectCadAgentJob(targetJob.id);
        }
        if (typeof syncCadContinuationBar === "function") syncCadContinuationBar();
      } catch (err) {
        if (err instanceof ProjectChanged) return;
        if (chip) {
          chip.className = "status-chip warn";
          chip.innerHTML = `<span class="dot-sm"></span>CAD Agent Unavailable`;
        }
      }
    }

    document.getElementById("btnRefreshCadAgent").addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Refreshing…", () => fetchCadAgentStatus(true)));

    document.getElementById("btnRunExecConsent")?.addEventListener("click", (e) => grantLocalAgentExecConsent(e.currentTarget));
    document.getElementById("btnToggleAiRigConsent")?.addEventListener("click", (e) => toggleAiRigControlConsent(e.currentTarget));
    document.getElementById("btnAvEnableConsentQuick")?.addEventListener("click", () => {
      const dr = document.getElementById("cadConnectorsDrawer");
      if (dr) { dr.dataset.userToggled = "1"; dr.open = true; }
      const card = document.getElementById("cadAiRigConsentCard");
      if (card && typeof card.scrollIntoView === "function") card.scrollIntoView({ behavior: "smooth", block: "center" });
    });
    document.getElementById("btnToggleActiveVisionArm")?.addEventListener("click", (e) => toggleActiveVisionArm(e.currentTarget));
    document.getElementById("btnAiRigEstop")?.addEventListener("click", (e) => triggerAiRigEmergencyStop(e.currentTarget));
    document.getElementById("btnRigAiStop")?.addEventListener("click", (e) => triggerAiRigEmergencyStop(e.currentTarget));
    document.getElementById("btnAiRigQuickDisarm")?.addEventListener("click", (e) => {
      if (activeVisionStatus?.session_armed) toggleActiveVisionArm(e.currentTarget);
    });
    document.getElementById("btnAiRigDismiss")?.addEventListener("click", () => {
      applyActiveVisionActivity(null);
    });
    document.getElementById("navAiRigChip")?.addEventListener("click", () => {
      switchTab("cad-agent");
      const bar = document.getElementById("cadActiveVisionBar");
      if (bar && typeof bar.scrollIntoView === "function") bar.scrollIntoView({ behavior: "smooth", block: "center" });
    });
    ["chkAutopilotEnabled", "chkAutopilotNbv", "autopilotNbvViews", "chkAutopilotClean", "chkAutopilotCad", "chkAutopilotQuiet"].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", () => persistAutopilotSettings());
    });
    document.getElementById("autoScanRecipe")?.addEventListener("change", () => {
      if (currentSession?.auto_pipeline?.enabled) persistAutopilotSettings();
    });
    document.getElementById("reconDetail")?.addEventListener("change", () => {
      renderReconPolyImpact();
      if (currentSession?.auto_pipeline?.enabled) persistAutopilotSettings();
    });
    document.getElementById("btnAutopilotArmRig")?.addEventListener("click", (e) => toggleActiveVisionArm(e.currentTarget));
    document.getElementById("btnAutopilotOpenSettings")?.addEventListener("click", () => {
      switchTab("cad-agent");
      const dr = document.getElementById("cadConnectorsDrawer");
      if (dr) { dr.dataset.userToggled = "1"; dr.open = true; }
      const card = document.getElementById("cadAiRigConsentCard");
      if (card && typeof card.scrollIntoView === "function") card.scrollIntoView({ behavior: "smooth", block: "center" });
    });
    document.getElementById("btnAutopilotOpenCad")?.addEventListener("click", async (e) => {
      const jid = e.currentTarget?.dataset?.jobId || "";
      switchTab("cad-agent");
      if (jid) await selectCadAgentJob(jid);
    });
    document.getElementById("avMaxShotsSelect")?.addEventListener("change", async (e) => {
      const sel = e.currentTarget;
      const val = Number(sel?.value);
      if (Number.isFinite(val) && val >= 1) {
        const ok = await updateActiveVisionBudget({ maxShots: val });
        if (!ok && sel && activeVisionStatus) {
          sel.value = String(Math.max(1, Number(activeVisionStatus.max_shots || 12)));
          renderActiveVisionBar(activeVisionStatus);
        }
      }
    });
    document.getElementById("btnAvAddShots6")?.addEventListener("click", (e) => updateActiveVisionBudget({ addShots: 6 }, e.currentTarget));
    document.getElementById("btnAvAddShots12")?.addEventListener("click", (e) => updateActiveVisionBudget({ addShots: 12 }, e.currentTarget));
    document.getElementById("btnAiRigAddShots")?.addEventListener("click", (e) => updateActiveVisionBudget({ addShots: 6 }, e.currentTarget));
    document.getElementById("btnAutopilotAddShots")?.addEventListener("click", (e) => updateActiveVisionBudget({ addShots: 6 }, e.currentTarget));
    document.getElementById("btnAvResetShots")?.addEventListener("click", (e) => resetActiveVisionShots(e.currentTarget));
    document.getElementById("btnCadManualPromote")?.addEventListener("click", (e) => {
      const btn = e.currentTarget;
      if (btn?.dataset?.mode === "override") return handleOverrideQaGate(btn);
      return handleManualPromoteCadJob(btn);
    });
    document.getElementById("btnDetectLocalModels").addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Refreshing…", () => refreshModelSurface("cad", { force: true })));

    document.getElementById("btnSaveCadConfig").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Saving…", async () => {
      const payload = {
        ai_provider: document.getElementById("cadAiProvider").value,
        model: document.getElementById("cadAiModel").value.trim(),
        base_url: document.getElementById("cadAiBaseUrl").value.trim(),
        cad_adapter: selectedCadAdapter,
      };
      const adObj = getSelectedCadAdapterObj();
      if (adapterSupportsMcpUrl(adObj)) {
        const mcpUrl = document.getElementById("cadMcpUrl")?.value.trim() || "";
        payload.cad_settings = mcpUrl ? { mcp_url: mcpUrl } : {};
      }
      const apiKey = typedCloudKey("cad", payload.ai_provider);
      if (apiKey) payload.api_key = apiKey;
      const res = await fetch("/api/cad-agent/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (handleCadAgentForbidden(res)) return;
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Config save failed", err.detail || res.statusText, "error");
        return;
      }
      clearTypedKey("cad");
      cadConnectorFormDirty = false;
      const dr = document.getElementById("cadConnectorsDrawer");
      if (dr) { dr.dataset.userToggled = "1"; dr.open = false; }
      await fetchCadAgentStatus(true);
      if (currentSession?.id) {
        await persistAutopilotSettings({
          cad_ai_provider: payload.ai_provider,
          cad_model: payload.model,
        });
      }
      refreshModelSurface("cad", { force: true });
      showToast("AI & CAD config saved", `${payload.ai_provider} (${payload.model || "default"}) → ${payload.cad_adapter} ready.`, "ok");
    }));

    document.getElementById("btnClearCadApiKey").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Clearing…", async () => {
      const res = await fetch("/api/cad-agent/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clear_api_key: true }),
      });
      if (handleCadAgentForbidden(res)) return;
      if (res.ok) {
        clearTypedKey("cad");
        await fetchCadAgentStatus();
        showToast("API key cleared", "", "warn");
      }
    }));

    document.getElementById("btnTestCadConn").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Testing…", async () => {
      const outEl = document.getElementById("cadTestResult");
      const testSlot = modelSurfaceDraft("cad").cacheKey;
      outEl.textContent = "Testing AI & CAD connectors…";
      const payload = {
        ai_provider: document.getElementById("cadAiProvider").value,
        model: document.getElementById("cadAiModel").value.trim(),
        base_url: document.getElementById("cadAiBaseUrl").value.trim(),
        cad_adapter: selectedCadAdapter,
      };
      const adObj = getSelectedCadAdapterObj();
      if (adapterSupportsMcpUrl(adObj)) {
        const mcpUrl = document.getElementById("cadMcpUrl")?.value.trim() || "";
        payload.cad_settings = mcpUrl ? { mcp_url: mcpUrl } : {};
      }
      const apiKey = typedCloudKey("cad", payload.ai_provider);
      if (apiKey) payload.api_key = apiKey;
      const res = await fetch("/api/cad-agent/test-connection", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (handleCadAgentForbidden(res)) { outEl.textContent = "Loopback or API token required."; return; }
      const out = await res.json().catch(() => ({ ok: false }));
      if (!res.ok) {
        const errTxt = out.detail || `HTTP ${res.status}`;
        outEl.innerHTML = `<span style="color:#fca5a5;">✕ ${escHtml(errTxt)}</span>`;
        showToast("Connection test failed", errTxt, "error");
        return;
      }
      const aiOk = Boolean(out.ai?.ok ?? out.ok);
      const cadOk = Boolean(out.cad?.ok ?? out.cad?.available);
      const compatOk = out.compatibility ? Boolean(out.compatibility.ok) : true;
      const aiMsg = out.ai?.message || (aiOk ? "AI reachable ✓" : "AI unreachable");
      const cadMsg = out.cad?.message || (cadOk ? "CAD ready ✓" : "CAD unavailable");
      const compatHtml = !compatOk && out.compatibility?.message
        ? `<div style="margin-top:4px;color:#fbbf24;">⚠ ${escHtml(out.compatibility.message)}</div>`
        : "";
      if (mergeTestConnectionModels(payload.ai_provider, out.ai, testSlot)) renderModelSurface("cad");
      outEl.innerHTML = `<span style="color:${aiOk ? "#34d399" : "#fbbf24"};">${aiOk ? "✓" : "✕"} AI:</span> ${escHtml(aiMsg)} &nbsp;·&nbsp; <span style="color:${cadOk ? "#34d399" : "#fbbf24"};">${cadOk ? "✓" : "✕"} CAD:</span> ${escHtml(cadMsg)}${compatHtml}`;
      const bothOk = aiOk && cadOk && compatOk;
      showToast(bothOk ? "AI & CAD verified" : (aiOk ? "Check CAD / compatibility" : "Connection check"), `${aiMsg} · ${cadMsg}`, bothOk ? "ok" : "warn");
    }));

    function renderMcpModalTab() {
      const pre = document.getElementById("mcpJsonPre");
      const btnStd = document.getElementById("btnMcpTabStandard");
      const btnOc = document.getElementById("btnMcpTabOpenCode");
      if (!pre || !lastMcpConfigData) return;
      const isOc = activeMcpConfigTab === "opencode";
      if (btnStd) btnStd.className = "sm " + (isOc ? "ghost" : "primary");
      if (btnOc) btnOc.className = "sm " + (isOc ? "primary" : "ghost");
      pre.textContent = isOc
        ? (lastMcpConfigData.opencode_mcp_json_text || JSON.stringify(lastMcpConfigData.opencode_mcp_json || {}, null, 2))
        : (lastMcpConfigData.mcp_json_text || JSON.stringify(lastMcpConfigData.mcp_json || {}, null, 2));
    }
    document.getElementById("btnMcpTabStandard")?.addEventListener("click", () => { activeMcpConfigTab = "standard"; renderMcpModalTab(); });
    document.getElementById("btnMcpTabOpenCode")?.addEventListener("click", () => { activeMcpConfigTab = "opencode"; renderMcpModalTab(); });

    async function openMcpConfigModal() {
      openModal(mcpConfigModal, closeMcpModal);
      const pre = document.getElementById("mcpJsonPre");
      const skillBox = document.getElementById("mcpSkillPathsBox");
      pre.textContent = "Generating universal mcp.json…";
      try {
        const res = await fetch(`/api/cad-agent/mcp-config?cad_adapter=${encodeURIComponent(selectedCadAdapter)}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        lastMcpConfigData = data;
        renderMcpModalTab();
        const skills = Array.isArray(data.skill_paths) ? data.skill_paths.join(" · ") : "skills/mesh-to-cad/SKILL.md";
        skillBox.innerHTML = `<b>CLI:</b> <code>${escHtml(data.cli_command || "bin/orbitscan-mcp")}</code> &nbsp;·&nbsp; <b>Skills:</b> <code>${escHtml(skills)}</code>`;
      } catch (err) {
        pre.textContent = `Could not load mcp.json: ${err.message}`;
      }
    }
    document.getElementById("btnOpenMcpModal").addEventListener("click", openMcpConfigModal);
    document.getElementById("btnCopyMcpInline").addEventListener("click", openMcpConfigModal);
    document.getElementById("btnCopyMcpJson").addEventListener("click", async () => {
      const txt = document.getElementById("mcpJsonPre").textContent;
      try {
        await navigator.clipboard.writeText(txt);
        showToast("Copied mcp.json", "Paste into Claude Code, Codex, Gemini CLI, Cursor, or Antigravity.", "ok");
      } catch (_) {
        showToast("Copy failed", "Select and copy the JSON snippet manually.", "warn");
      }
    });

    document.getElementById("btnAnalyzeMesh").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Inspecting…", async () => {
      const sid = currentSession?.id;
      if (!sid) return;
      renderCadStageTrack("inspect", "running");
      document.getElementById("cadJobLog").textContent = `Running inspect_scan_mesh, slice_cross_sections, detect_primitive_features, qa_printability, and render_comparison_views on ${currentSession.name}…`;
      const res = await projectFetch(`/api/cad-agent/analyze/${encodeURIComponent(sid)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (handleCadAgentForbidden(res)) return;
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        renderCadStageTrack("inspect", "error");
        document.getElementById("cadJobLog").textContent = `Scan inspection failed: ${err.detail || res.statusText}`;
        showToast("Scan inspection failed", err.detail || res.statusText, "error");
        return;
      }
      const out = await res.json();
      renderCadStageTrack("features", "done");
      const extText = formatExtentsMm(out.inspection?.extents_mm) || "--";
      const holes = (out.features?.holes || out.features?.circular_features || []).length;
      const qa = out.printability || {};
      document.getElementById("cadJobStatusBadge").className = "badge b-pass";
      document.getElementById("cadJobStatusBadge").textContent = "ANALYZED";
      document.getElementById("cadAnalysisSummary").innerHTML = `
        <b>${escHtml(currentSession.name)}</b> · Extents: <b>${escHtml(extText)} mm</b>
        · ${out.inspection?.watertight ? "Watertight ✓" : "Open mesh"} · ${holes} circular feature${holes === 1 ? "" : "s"}
        · ${escHtml(formatBedFitText(qa))}
      `;
      if (out.comparison_png_url) {
        setCadPreviewImage(out.comparison_png_url, "4-View Mesh Comparison", String(Date.now()));
        document.getElementById("cadComparisonBox").style.display = "flex";
      }
      const artBox = document.getElementById("cadArtifactLinks");
      const links = [
        out.analysis_json_url ? { name: "mesh_analysis.json", url: out.analysis_json_url } : null,
        out.handoff_md_url ? { name: "agent_handoff.md", url: out.handoff_md_url } : null,
        out.comparison_png_url ? { name: "comparison_views.png", url: out.comparison_png_url } : null,
      ].filter(Boolean);
      if (links.length) {
        artBox.style.display = "flex";
        renderArtifactPreviewLinks(artBox, links);
      }
      document.getElementById("cadJobLog").textContent = JSON.stringify({
        extents_mm: out.inspection?.extents_mm,
        triangles: out.inspection?.triangles,
        watertight: out.inspection?.watertight,
        planes: (out.features?.dominant_planes || []).length,
        circular_features: holes,
        printability_grade: qa.grade || (qa.watertight ? "pass" : "warn"),
      }, null, 2);
      showToast("Scan inspection complete", "Size, holes, printability and the 4-view preview are in the Agent Work panel.", "ok");
    }));

    let cadContextGoal = "exact_replica";
    const cadContextFlags = new Set();
    let cadContextDirty = false;

    function setCadRebuildGoal(goal, opts) {
      const next = Object.prototype.hasOwnProperty.call(CAD_GOAL_HINTS, goal) ? goal : "exact_replica";
      const markDirty = opts ? opts.markDirty !== false : true;
      cadContextGoal = next;
      const group = document.getElementById("cadGoalGroup");
      if (group) {
        group.querySelectorAll('button[role="radio"]').forEach(btn => {
          const active = btn.dataset.goal === next;
          btn.classList.toggle("active", active);
          btn.setAttribute("aria-checked", active ? "true" : "false");
          btn.tabIndex = active ? 0 : -1;
        });
      }
      const hint = document.getElementById("cadGoalHint");
      if (hint) hint.textContent = CAD_GOAL_HINTS[next];
      if (markDirty) cadContextDirty = true;
    }

    function syncCadFlagChip(btn, active) {
      if (!btn) return;
      const flag = btn.dataset.flag || "";
      const baseLabel = btn.dataset.label || CAD_FEATURE_FLAG_LABELS[flag] || "";
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      btn.classList.toggle("active", active);
      btn.textContent = active ? `✓ ${baseLabel}` : baseLabel;
    }

    function clearCadMeasurementError() {
      const errEl = document.getElementById("cadMeasurementsError");
      if (errEl) {
        errEl.hidden = true;
        errEl.textContent = "";
      }
      const list = document.getElementById("cadMeasurementsList");
      if (list) list.querySelectorAll(".cad-meas-row.invalid").forEach(r => r.classList.remove("invalid"));
    }

    function updateCadContextBadge() {
      const badge = document.getElementById("cadContextBadge");
      const purpose = (document.getElementById("cadPurpose")?.value || "").trim();
      const list = document.getElementById("cadMeasurementsList");
      const rows = list ? Array.from(list.querySelectorAll(".cad-meas-row")) : [];
      const nonEmptyRows = rows.filter(r => {
        const feat = (r.querySelector(".cad-meas-feature")?.value || "").trim();
        const mm = (r.querySelector(".cad-meas-mm")?.value || "").trim();
        return Boolean(feat || mm);
      }).length;
      const addBtn = document.getElementById("btnAddCadMeasurement");
      if (addBtn) addBtn.disabled = rows.length >= CAD_MAX_MEASUREMENTS;
      const count = (purpose ? 1 : 0) + cadContextFlags.size + nonEmptyRows;
      if (badge) {
        badge.hidden = count === 0;
        badge.textContent = count > 0 ? `${count} set` : "";
      }
    }

    function addCadMeasurementRow(feature, mm, opts) {
      const list = document.getElementById("cadMeasurementsList");
      if (!list) return null;
      const existing = list.querySelectorAll(".cad-meas-row");
      if (existing.length >= CAD_MAX_MEASUREMENTS) {
        updateCadContextBadge();
        return null;
      }
      const focus = opts ? opts.focus !== false : true;
      const markDirty = opts ? opts.markDirty !== false : true;

      const row = document.createElement("div");
      row.className = "cad-meas-row";

      const featInput = document.createElement("input");
      featInput.type = "text";
      featInput.className = "cad-meas-feature";
      featInput.maxLength = 80;
      featInput.placeholder = "Feature (e.g. Bore Ø)";
      featInput.setAttribute("aria-label", "Measured feature name");
      featInput.value = typeof feature === "string" ? feature : "";

      const mmInput = document.createElement("input");
      mmInput.type = "number";
      mmInput.className = "cad-meas-mm";
      mmInput.step = "0.1";
      mmInput.min = "0.1";
      mmInput.max = "5000";
      mmInput.placeholder = "mm";
      mmInput.setAttribute("aria-label", "Measurement in millimeters");
      mmInput.value = (mm !== undefined && mm !== null && mm !== "") ? String(mm) : "";

      const rmBtn = document.createElement("button");
      rmBtn.type = "button";
      rmBtn.className = "sm ghost cad-meas-remove";
      rmBtn.setAttribute("aria-label", "Remove caliper dimension");
      rmBtn.textContent = "✕";

      const onInput = () => {
        cadContextDirty = true;
        clearCadMeasurementError();
        updateCadContextBadge();
      };
      featInput.addEventListener("input", onInput);
      mmInput.addEventListener("input", onInput);
      rmBtn.addEventListener("click", () => {
        row.remove();
        cadContextDirty = true;
        clearCadMeasurementError();
        updateCadContextBadge();
      });

      row.appendChild(featInput);
      row.appendChild(mmInput);
      row.appendChild(rmBtn);
      list.appendChild(row);
      if (markDirty) cadContextDirty = true;
      updateCadContextBadge();
      if (focus && typeof featInput.focus === "function") featInput.focus();
      return row;
    }

    function collectCadContext() {
      clearCadMeasurementError();
      const purpose = (document.getElementById("cadPurpose")?.value || "").trim().slice(0, 400);
      const flags = Object.keys(CAD_FEATURE_FLAG_LABELS).filter(f => cadContextFlags.has(f));
      const list = document.getElementById("cadMeasurementsList");
      const rows = list ? Array.from(list.querySelectorAll(".cad-meas-row")) : [];
      const measurements = [];
      for (const row of rows) {
        const featInput = row.querySelector(".cad-meas-feature");
        const mmInput = row.querySelector(".cad-meas-mm");
        const feat = (featInput?.value || "").trim();
        const mmRaw = (mmInput?.value || "").trim();
        if (!feat && !mmRaw) continue;
        if (!feat || !mmRaw) {
          row.classList.add("invalid");
          return {
            ok: false,
            error: "Fill both the feature name and millimeter value, or remove the incomplete row.",
            badInput: !feat ? featInput : mmInput,
          };
        }
        const mmVal = Number(mmRaw);
        if (!Number.isFinite(mmVal) || mmVal < 0.1 || mmVal > 5000.0) {
          row.classList.add("invalid");
          return {
            ok: false,
            error: "Caliper dimensions must be between 0.1 and 5000 mm.",
            badInput: mmInput,
          };
        }
        if (measurements.length < CAD_MAX_MEASUREMENTS) {
          measurements.push({ feature: feat.slice(0, 80), mm: Math.round(mmVal * 1000) / 1000 });
        }
      }
      const isDefault = cadContextGoal === "exact_replica"
        && flags.length === 0
        && measurements.length === 0
        && !purpose;
      if (isDefault) return { ok: true, cadContext: undefined };
      return {
        ok: true,
        cadContext: {
          rebuild_goal: cadContextGoal,
          feature_flags: flags,
          critical_measurements: measurements,
          part_function: purpose,
        },
      };
    }

    function resetCadContextForm(opts) {
      const includeGoal = opts ? opts.includeGoal !== false : true;
      const collapseDrawer = opts ? opts.collapseDrawer !== false : true;
      const markDirty = Boolean(opts && opts.markDirty);
      if (includeGoal) setCadRebuildGoal("exact_replica", { markDirty: false });
      cadContextFlags.clear();
      const flagsGroup = document.getElementById("cadFeatureFlagsGroup");
      if (flagsGroup) {
        flagsGroup.querySelectorAll(".cad-flag-chip").forEach(btn => syncCadFlagChip(btn, false));
      }
      const purposeEl = document.getElementById("cadPurpose");
      if (purposeEl) purposeEl.value = "";
      const list = document.getElementById("cadMeasurementsList");
      if (list) list.replaceChildren();
      clearCadMeasurementError();
      const drawer = document.getElementById("cadContextDrawer");
      if (drawer && collapseDrawer) drawer.open = false;
      const maxAttEl = document.getElementById("cadMaxAttempts");
      if (maxAttEl) maxAttEl.value = "8";
      updateCadContextBadge();
      cadContextDirty = markDirty;
    }

    function hydrateCadContextFromSession(session, opts) {
      const force = Boolean(opts && opts.force);
      if (!force && cadContextDirty) return;
      const ctx = session?.last_cad_context || session?.auto_pipeline?.cad_context;
      if (!ctx || typeof ctx !== "object") return;
      resetCadContextForm({ includeGoal: true, collapseDrawer: false, markDirty: false });
      if (typeof ctx.rebuild_goal === "string") {
        setCadRebuildGoal(ctx.rebuild_goal, { markDirty: false });
      }
      const purposeEl = document.getElementById("cadPurpose");
      if (purposeEl && typeof ctx.part_function === "string") {
        purposeEl.value = ctx.part_function.trim().slice(0, 400);
      }
      if (Array.isArray(ctx.feature_flags)) {
        const flagsGroup = document.getElementById("cadFeatureFlagsGroup");
        ctx.feature_flags.forEach(f => {
          if (Object.prototype.hasOwnProperty.call(CAD_FEATURE_FLAG_LABELS, f)) {
            cadContextFlags.add(f);
          }
        });
        if (flagsGroup) {
          flagsGroup.querySelectorAll(".cad-flag-chip").forEach(btn => {
            syncCadFlagChip(btn, cadContextFlags.has(btn.dataset.flag));
          });
        }
      }
      if (Array.isArray(ctx.critical_measurements)) {
        ctx.critical_measurements.slice(0, CAD_MAX_MEASUREMENTS).forEach(item => {
          if (!item || typeof item !== "object") return;
          const feat = typeof item.feature === "string" ? item.feature.trim() : "";
          const mm = Number(item.mm);
          if (feat && Number.isFinite(mm) && mm >= 0.1 && mm <= 5000.0) {
            addCadMeasurementRow(feat, mm, { focus: false, markDirty: false });
          }
        });
      }
      updateCadContextBadge();
      cadContextDirty = false;
    }


    function triggerRefineMissedFaces(job, targetFaces) {
      const promptText = buildMissedFacePrompt(targetFaces);
      if (isCadJobRevisable(job)) {
        openCadAnnotateModal(job, { preferredImage: "cad_vs_scan_views.png", prefillNotes: promptText });
        return;
      }
      const drawer = document.getElementById("cadContextDrawer");
      if (drawer) drawer.open = true;
      if (typeof cadNotesHoldProject !== "undefined" && cadNotesHoldProject) {
        focusCadNotes(promptText);
        return;
      }
      const notesEl = document.getElementById("cadNotes");
      if (notesEl) {
        const cur = notesEl.value.trim();
        if (!cur) notesEl.value = promptText;
        else if (!cur.includes(promptText)) notesEl.value = `${cur}\n${promptText}`;
      }
      const anchor = document.getElementById("cadGoalGroup") || notesEl;
      if (anchor && typeof anchor.scrollIntoView === "function") {
        anchor.scrollIntoView({ behavior: "smooth", block: "start" });
      }
      if (notesEl && typeof notesEl.focus === "function") notesEl.focus();
    }

    async function inspectCadFaceIn3D(faceKey) {
      const vpPanel = document.getElementById("cadViewportPanel");
      if (vpPanel && typeof vpPanel.scrollIntoView === "function") {
        vpPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      if (cadHeatmapMeta?.available && typeof toggleCadHeatmap === "function") {
        if (!cadViewport.isHeatmapActive()) {
          await toggleCadHeatmap(true);
        }
      } else {
        const cmpBox = document.getElementById("cadComparisonBox");
        if (cmpBox && typeof cmpBox.scrollIntoView === "function") {
          cmpBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      }
      if (faceKey && typeof cadViewport.orientToFace === "function" && cadViewport.hasMesh()) {
        cadViewport.orientToFace(faceKey);
      }
      if (typeof showToast === "function") {
        showToast(
          faceKey ? `Inspecting ${String(faceKey).toUpperCase()} face` : "3D Heatmap ready",
          "Green = close fit · Red = CAD sticks out · Blue = CAD recessed.",
          "info",
          4500
        );
      }
    }

    function renderCadPerFaceAccuracy(job) {
      const box = document.getElementById("cadPerFaceBox");
      const grid = document.getElementById("cadPerFaceGrid");
      const caption = document.getElementById("cadPerFaceCaption");
      const legend = document.getElementById("cadPerFaceLegend");
      const insight = document.getElementById("cadPerFaceInsight");
      const actions = document.getElementById("cadPerFaceActions");
      const refineBtn = document.getElementById("btnRefineMissedAreas");
      const inspectHmBtn = document.getElementById("btnInspectHeatmapFromFaces");
      const overrideQaBtn = document.getElementById("btnOverrideQaGate");
      if (!box || !grid) return;

      const st = String(job?.status || "").toLowerCase();
      const perFace = job?.deviation?.per_face_mm;
      const isInFlight = st === "running" || st === "queued" || st === "waiting_input";
      const hasAnyValue = Boolean(
        perFace && typeof perFace === "object"
        && CAD_FACE_SPECS.some(([key]) => typeof perFace[key] === "number" && Number.isFinite(perFace[key]))
      );
      if (!job || isInFlight || !hasAnyValue) {
        box.style.display = "none";
        grid.replaceChildren();
        if (caption) { caption.hidden = true; caption.textContent = ""; }
        if (legend) legend.textContent = "";
        if (insight) { insight.hidden = true; insight.replaceChildren(); }
        if (actions) actions.hidden = true;
        if (refineBtn) refineBtn.hidden = true;
        if (inspectHmBtn) { inspectHmBtn.hidden = true; inspectHmBtn.onclick = null; }
        if (overrideQaBtn) { overrideQaBtn.hidden = true; overrideQaBtn.onclick = null; }
        return;
      }

      const summary = typeof summarizePerFaceAccuracy === "function" ? summarizePerFaceAccuracy(job) : null;
      const faceMetaByKey = new Map(
        (summary && Array.isArray(summary.faces) ? summary.faces : []).map((f) => [f.key, f])
      );
      if (legend) {
        legend.textContent = summary?.legendText
          || "Each number is the worst 5% (P95) gap between the CAD model and raw scan on surfaces facing that side.";
      }

      grid.replaceChildren();
      const missedFaces = [];
      let passCount = 0;

      CAD_FACE_SPECS.forEach(([key, label]) => {
        const raw = perFace[key];
        const val = (typeof raw === "number" && Number.isFinite(raw)) ? raw : null;
        const fMeta = faceMetaByKey.get(key) || null;
        let badgeCls = "b-muted";
        let icon = "—";
        let statusTxt = "not measured";
        let displayVal = "—";
        if (val !== null) {
          displayVal = `${val.toFixed(2)} mm`;
          if (val <= 0.50) {
            badgeCls = "b-pass";
            icon = "✓";
            statusTxt = "within tolerance";
            passCount += 1;
          } else if (val <= 1.50) {
            badgeCls = "b-warn";
            icon = "!";
            statusTxt = "minor mismatch";
            missedFaces.push({ key, label, mm: val });
          } else {
            badgeCls = "b-fail";
            icon = "✕";
            statusTxt = "missed area";
            missedFaces.push({ key, label, mm: val });
          }
        }

        const clickable = val !== null && val > 0.50;
        const chip = document.createElement(clickable ? "button" : "div");
        if (clickable) chip.type = "button";
        else chip.setAttribute("role", "listitem");
        chip.className = `cad-face-chip badge ${badgeCls}`;
        chip.dataset.face = key;
        if (fMeta?.guidanceText) chip.title = fMeta.guidanceText;
        chip.setAttribute(
          "aria-label",
          clickable
            ? `${label} face: ${displayVal} (${statusTxt}). Click to refine this face.`
            : `${label} face: ${val === null ? statusTxt : `${displayVal} (${statusTxt})`}`
        );

        const nameSpan = document.createElement("span");
        nameSpan.className = "cad-face-name";
        nameSpan.textContent = label;
        const valSpan = document.createElement("span");
        valSpan.className = "cad-face-val";
        valSpan.textContent = val === null ? icon : `${icon} ${displayVal}`;
        chip.appendChild(nameSpan);
        chip.appendChild(valSpan);

        if (clickable) {
          chip.addEventListener("click", () => triggerRefineMissedFaces(job, [{ key, label, mm: val }]));
        }
        grid.appendChild(chip);
      });

      missedFaces.sort((a, b) => b.mm - a.mm);
      const gradeUpper = String(job.deviation?.grade || "").trim().toUpperCase();
      const needsRefine = missedFaces.length > 0 || gradeUpper === "WARN" || gradeUpper === "FAIL";
      const allSixPass = passCount === CAD_FACE_SPECS.length && !needsRefine;
      const canOverrideQa = typeof canOverrideCadQaGate === "function" && canOverrideCadQaGate(job);

      if (insight) {
        if (summary && (needsRefine || job.qa_overridden === true)) {
          const kids = [];
          if (summary.summaryMetricsText) {
            const mDiv = document.createElement("div");
            mDiv.className = "cad-per-face-insight-metrics";
            mDiv.textContent = summary.summaryMetricsText;
            kids.push(mDiv);
          }
          if (summary.complexShapeNote) {
            const nDiv = document.createElement("div");
            nDiv.className = "cad-per-face-insight-note";
            nDiv.textContent = summary.complexShapeNote;
            kids.push(nDiv);
          }
          const detailFaces = (summary.faces || [])
            .filter((f) => f.p95Mm !== null && f.p95Mm > 0.50)
            .sort((a, b) => b.p95Mm - a.p95Mm);
          if (detailFaces.length > 0) {
            const listDiv = document.createElement("div");
            listDiv.className = "cad-per-face-breakdown";
            detailFaces.forEach((f) => {
              const row = document.createElement("div");
              row.className = "cad-face-detail-row";
              const meta = document.createElement("div");
              meta.className = "cad-face-detail-meta";
              const heading = document.createElement("div");
              const dirTxt = f.direction ? ` (${f.direction})` : "";
              const medTxt = f.medianMm !== null ? `med ${f.medianMm.toFixed(2)} mm · ` : "";
              heading.textContent = `${f.label}${dirTxt}: ${medTxt}P95 ${f.p95Mm.toFixed(2)} mm — ${f.issueTag}`;
              heading.style.fontWeight = "700";
              heading.style.color = "var(--text)";
              const desc = document.createElement("div");
              desc.style.color = "var(--muted)";
              desc.style.fontSize = "11px";
              desc.textContent = f.guidanceText;
              meta.appendChild(heading);
              meta.appendChild(desc);

              const rowActs = document.createElement("div");
              rowActs.className = "cad-face-detail-actions";
              const viewBtn = document.createElement("button");
              viewBtn.type = "button";
              viewBtn.className = "sm ghost";
              viewBtn.textContent = "View";
              viewBtn.setAttribute("aria-label", `Inspect ${f.label} face in 3D Heatmap`);
              viewBtn.addEventListener("click", () => {
                if (typeof inspectCadFaceIn3D === "function") inspectCadFaceIn3D(f.key);
              });
              rowActs.appendChild(viewBtn);
              row.appendChild(meta);
              row.appendChild(rowActs);
              listDiv.appendChild(row);
            });
            kids.push(listDiv);
          }
          insight.replaceChildren(...kids);
          insight.hidden = kids.length === 0;
        } else {
          insight.replaceChildren();
          insight.hidden = true;
        }
      }

      if (caption) {
        if (job.qa_overridden === true) {
          caption.hidden = false;
          caption.className = "cad-per-face-caption pass";
          caption.textContent = "Approved by user (QA override · raw metrics shown)";
        } else if (allSixPass) {
          caption.hidden = false;
          caption.className = "cad-per-face-caption pass";
          caption.textContent = "All 6 faces within 0.50 mm";
        } else {
          caption.hidden = true;
          caption.className = "cad-per-face-caption";
          caption.textContent = "";
        }
      }
      if (actions && refineBtn) {
        const showActions = needsRefine || canOverrideQa;
        if (showActions) {
          actions.hidden = false;
          if (needsRefine) {
            refineBtn.hidden = false;
            refineBtn.textContent = isCadJobRevisable(job)
              ? "✨ Refine Missed Areas"
              : "Retry with Missed-Face Hints";
            refineBtn.onclick = () => triggerRefineMissedFaces(job, missedFaces);
          } else {
            refineBtn.hidden = true;
            refineBtn.onclick = null;
          }
          if (inspectHmBtn) {
            if (needsRefine) {
              inspectHmBtn.hidden = false;
              inspectHmBtn.onclick = () => {
                if (typeof inspectCadFaceIn3D === "function") inspectCadFaceIn3D(summary?.worstFaceKey || null);
              };
            } else {
              inspectHmBtn.hidden = true;
              inspectHmBtn.onclick = null;
            }
          }
          if (overrideQaBtn) {
            if (canOverrideQa) {
              overrideQaBtn.hidden = false;
              overrideQaBtn.onclick = () => {
                if (typeof handleOverrideQaGate === "function") handleOverrideQaGate(overrideQaBtn, job);
              };
            } else {
              overrideQaBtn.hidden = true;
              overrideQaBtn.onclick = null;
            }
          }
        } else {
          actions.hidden = true;
          refineBtn.onclick = null;
          if (inspectHmBtn) { inspectHmBtn.hidden = true; inspectHmBtn.onclick = null; }
          if (overrideQaBtn) { overrideQaBtn.hidden = true; overrideQaBtn.onclick = null; }
        }
      }
      box.style.display = "flex";
    }

    (function bindCadContextControls() {
      const goalGroup = document.getElementById("cadGoalGroup");
      if (goalGroup) {
        const goalBtns = Array.from(goalGroup.querySelectorAll('button[role="radio"]'));
        goalBtns.forEach((btn, idx) => {
          btn.addEventListener("click", () => {
            setCadRebuildGoal(btn.dataset.goal, { markDirty: true });
            if (typeof onCadBriefFormChanged === "function") onCadBriefFormChanged();
          });
          btn.addEventListener("keydown", (ev) => {
            if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(ev.key)) return;
            ev.preventDefault();
            const step = (ev.key === "ArrowRight" || ev.key === "ArrowDown") ? 1 : -1;
            const nextBtn = goalBtns[(idx + step + goalBtns.length) % goalBtns.length];
            setCadRebuildGoal(nextBtn.dataset.goal, { markDirty: true });
            if (typeof onCadBriefFormChanged === "function") onCadBriefFormChanged();
            nextBtn.focus();
          });
        });
      }
      document.getElementById("cadPurpose")?.addEventListener("input", () => {
        cadContextDirty = true;
        updateCadContextBadge();
        if (typeof onCadBriefFormChanged === "function") onCadBriefFormChanged();
      });
      document.getElementById("cadFeatureFlagsGroup")?.querySelectorAll(".cad-flag-chip").forEach(btn => {
        btn.addEventListener("click", () => {
          const flag = btn.dataset.flag;
          if (!Object.prototype.hasOwnProperty.call(CAD_FEATURE_FLAG_LABELS, flag)) return;
          const active = !cadContextFlags.has(flag);
          if (active) cadContextFlags.add(flag);
          else cadContextFlags.delete(flag);
          syncCadFlagChip(btn, active);
          cadContextDirty = true;
          updateCadContextBadge();
          if (typeof onCadBriefFormChanged === "function") onCadBriefFormChanged();
        });
      });
      document.getElementById("btnAddCadMeasurement")?.addEventListener("click", () => {
        addCadMeasurementRow("", "", { focus: true, markDirty: true });
      });
      document.getElementById("btnResetCadContext")?.addEventListener("click", () => {
        resetCadContextForm({ includeGoal: false, collapseDrawer: false, markDirty: true });
        if (typeof onCadBriefFormChanged === "function") onCadBriefFormChanged();
      });
      updateCadContextBadge();
    })();

    const CAD_DEFAULT_NOTES_LABEL = "Brief Notes (Optional)";
    const CAD_DEFAULT_NOTES_PLACEHOLDER = "Optional — leave blank and AI decides cleanly without over-asking (e.g. M5 mounting holes, reinforce broken tab)…";
    const CAD_CONTINUE_NOTES_LABEL = "Follow-Up Refinement Instructions";
    const CAD_CONTINUE_NOTES_PLACEHOLDER = "Describe what to improve on the current CAD (e.g. Add the AC prong cutouts on top and embossed Milwaukee text on the side)…";
    const CAD_ALLOWED_MAX_ATTEMPTS = new Set([5, 8, 10, 12]);
    let cadContinuationMode = "fresh";
    let cadContinuationUserPicked = false;
    let cadContinuationTargetJobId = null;
    let cadContinuationClearedJobId = null;

    function getCadMaxAttempts() {
      const raw = Number(document.getElementById("cadMaxAttempts")?.value || 8);
      return CAD_ALLOWED_MAX_ATTEMPTS.has(raw) ? raw : 8;
    }

    function clearCadContinueError() {
      const errEl = document.getElementById("cadContinueError");
      if (errEl) {
        errEl.hidden = true;
        errEl.textContent = "";
      }
    }

    function getCadContinuationTarget(sessionArg, jobArg) {
      const sess = sessionArg !== undefined ? sessionArg : (typeof currentSession !== "undefined" ? currentSession : null);
      const job = jobArg !== undefined ? jobArg : (typeof activeCadJobObj !== "undefined" ? activeCadJobObj : null);
      return getCadContinuationTargetCore(sess, job, {
        codeExecEnabled: Boolean(cadAgentStatus?.code_exec_enabled),
        stlUrl: job ? cadJobStlUrl(job) : null,
      });
    }

    function syncCadContinuationBar(sessionArg, jobArg) {
      const bar = document.getElementById("cadContinuationBar");
      const summaryEl = document.getElementById("cadContinuationSummary");
      const btnContinue = document.getElementById("btnCadModeContinue");
      const btnFresh = document.getElementById("btnCadModeFresh");
      const runBtn = document.getElementById("btnRunCadAgent");
      const notesLabel = document.getElementById("cadNotesLabel");
      const notesEl = document.getElementById("cadNotes");

      const target = getCadContinuationTarget(sessionArg, jobArg);
      if (!target || (cadContinuationClearedJobId && cadContinuationClearedJobId === target.jobId)) {
        cadContinuationMode = "fresh";
        cadContinuationTargetJobId = null;
        if (bar) bar.hidden = true;
        if (summaryEl) summaryEl.textContent = "";
        if (runBtn && !runBtn.disabled) runBtn.textContent = "✨ AI Mesh → CAD";
        if (notesLabel) notesLabel.textContent = CAD_DEFAULT_NOTES_LABEL;
        if (notesEl) notesEl.placeholder = CAD_DEFAULT_NOTES_PLACEHOLDER;
        if (typeof handCadNotesOver === "function") handCadNotesOver();
        clearCadContinueError();
        return null;
      }

      if (target.jobId !== cadContinuationTargetJobId) {
        cadContinuationTargetJobId = target.jobId;
        if (!cadContinuationUserPicked) cadContinuationMode = "continue";
      }

      const isContinue = cadContinuationMode === "continue";
      if (bar) bar.hidden = false;
      if (btnContinue) {
        btnContinue.classList.toggle("active", isContinue);
        btnContinue.setAttribute("aria-pressed", isContinue ? "true" : "false");
      }
      if (btnFresh) {
        btnFresh.classList.toggle("active", !isContinue);
        btnFresh.setAttribute("aria-pressed", !isContinue ? "true" : "false");
      }
      if (summaryEl) {
        if (isContinue) {
          const parts = [`Job ${target.jobId}`];
          parts.push(target.revisionCount > 0 ? `Rev #${target.revisionCount}` : "Initial CAD");
          if (target.attemptCount > 0) {
            parts.push(`${target.attemptCount} attempt${target.attemptCount === 1 ? "" : "s"}`);
          }
          if (target.grade) parts.push(`Grade ${target.grade.toUpperCase()}`);
          else if (target.status) parts.push(target.status);
          summaryEl.textContent = `Continuing ${parts.join(" · ")}`;
        } else {
          summaryEl.textContent = "Starting a fresh parametric rebuild from the original calibrated scan. Replaces project CAD when QA passes (or click Replace Project CAD afterward).";
        }
      }
      if (runBtn && !runBtn.disabled) {
        runBtn.textContent = isContinue ? "✨ Continue Refining CAD" : "✨ AI Mesh → CAD";
      }
      if (notesLabel) {
        notesLabel.textContent = isContinue ? CAD_CONTINUE_NOTES_LABEL : CAD_DEFAULT_NOTES_LABEL;
      }
      if (notesEl) {
        notesEl.placeholder = isContinue ? CAD_CONTINUE_NOTES_PLACEHOLDER : CAD_DEFAULT_NOTES_PLACEHOLDER;
      }
      if (typeof handCadNotesOver === "function") handCadNotesOver();
      return target;
    }

    function setCadContinuationMode(mode, opts) {
      cadContinuationMode = mode === "continue" ? "continue" : "fresh";
      if (!opts || opts.userPicked !== false) cadContinuationUserPicked = true;
      clearCadContinueError();
      syncCadContinuationBar();
    }

    function resetCadContinuationState() {
      cadContinuationMode = "fresh";
      cadContinuationUserPicked = false;
      cadContinuationTargetJobId = null;
      cadContinuationClearedJobId = null;
      const maxAttEl = document.getElementById("cadMaxAttempts");
      if (maxAttEl) maxAttEl.value = "8";
      clearCadContinueError();
      syncCadContinuationBar(null, null);
    }

    function handleCadClearAndStartFresh() {
      const target = getCadContinuationTarget();
      if (target) {
        const askConfirm = typeof confirm === "function"
          ? confirm
          : (typeof window !== "undefined" && typeof window.confirm === "function" ? window.confirm.bind(window) : null);
        if (askConfirm && !askConfirm("Switch to starting a fresh CAD rebuild from the original scan? Your original 3D scan will NOT be deleted, and draft notes will be cleared.")) {
          return false;
        }
        cadContinuationClearedJobId = target.jobId;
      }
      cadContinuationMode = "fresh";
      cadContinuationUserPicked = true;
      const notesEl = document.getElementById("cadNotes");
      if (notesEl) notesEl.value = "";
      clearCadContinueError();
      syncCadContinuationBar();
      if (typeof showToast === "function") {
        showToast("Switched to Start Fresh", "Your original scan is untouched — ready for a fresh CAD rebuild.", "info");
      }
      return true;
    }

    (function bindCadContinuationControls() {
      document.getElementById("btnCadModeContinue")?.addEventListener("click", () => {
        setCadContinuationMode("continue", { userPicked: true });
      });
      document.getElementById("btnCadModeFresh")?.addEventListener("click", () => {
        setCadContinuationMode("fresh", { userPicked: true });
      });
      document.getElementById("btnCadClearAndFresh")?.addEventListener("click", () => {
        handleCadClearAndStartFresh();
      });
      document.getElementById("cadNotes")?.addEventListener("input", () => {
        clearCadContinueError();
      });
      syncCadContinuationBar();
    })();

    document.getElementById("btnRunCadAgent").addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Launching…", async () => {
      const sid = currentSession?.id;
      if (!sid) return;
      clearCadContinueError();
      const ctxResult = typeof collectCadContext === "function" ? collectCadContext() : { ok: true, cadContext: undefined };
      if (!ctxResult.ok) {
        const drawer = document.getElementById("cadContextDrawer");
        if (drawer) drawer.open = true;
        const errEl = document.getElementById("cadMeasurementsError");
        if (errEl) {
          errEl.textContent = ctxResult.error;
          errEl.hidden = false;
        }
        if (ctxResult.badInput && typeof ctxResult.badInput.focus === "function") ctxResult.badInput.focus();
        return;
      }
      const maxAttempts = getCadMaxAttempts();
      const continueTarget = getCadContinuationTarget();
      const isContinuing = Boolean(
        continueTarget && cadContinuationMode === "continue"
        && !(cadContinuationClearedJobId && cadContinuationClearedJobId === continueTarget.jobId)
      );
      if (isContinuing) {
        const notesEl = document.getElementById("cadNotes");
        const instructions = (notesEl?.value || "").trim();
        if (!instructions) {
          const errEl = document.getElementById("cadContinueError");
          if (errEl) {
            errEl.textContent = "Enter a brief follow-up instruction describing what to improve on the current CAD (or switch to Start Fresh from Scan).";
            errEl.hidden = false;
          }
          if (notesEl && typeof notesEl.focus === "function") notesEl.focus();
          return;
        }
        const outScalePct = Number(document.getElementById("cadOutputScalePct")?.value || 100);
        const outScaleFactor = Number.isFinite(outScalePct) && outScalePct >= 5 && outScalePct <= 2000
          ? Number((outScalePct / 100).toFixed(6))
          : undefined;
        const continuePayload = {
          instructions,
          cad_context: ctxResult.cadContext,
          include_scan_photos: true,
          scan_photo_count: Number(typeof studioDefaults !== "undefined" ? (studioDefaults?.default_cad_scan_photo_count || 8) : 8),
          max_attempts: maxAttempts,
          ...(outScaleFactor && Math.abs(outScaleFactor - 1.0) > 1e-4 ? { output_scale: outScaleFactor } : {}),
        };
        const res = await projectFetch(`/api/cad-agent/jobs/${encodeURIComponent(continueTarget.jobId)}/request-changes`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(continuePayload),
        });
        if (handleCadAgentForbidden(res)) return;
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("CAD refinement failed", err.detail || res.statusText, "error");
          return;
        }
        const out = await res.json();
        if (typeof announceRunBrief === "function") announceRunBrief("CAD refinement", { notes: instructions, runKey: `${continueTarget.jobId}:${out.revision || ""}` });
        if (notesEl) notesEl.value = "";
        if (out.job) renderCadJobDetail(out.job);
        await fetchCadAgentStatus();
        await selectCadAgentJob(continueTarget.jobId);
        if (typeof setTimeout === "function") setTimeout(() => syncCadContinuationBar(), 0);
        showToast(
          `Refining Current CAD${out.revision ? ` (Rev #${out.revision})` : ""}`,
          `Sent follow-up refinement for job ${continueTarget.jobId} (max ${maxAttempts} attempts).`,
          "ok"
        );
        return;
      }
      const measRaw = document.getElementById("cadMeasurementMm").value.trim();
      const confirmScale = Boolean(document.getElementById("cadConfirmScale1to1")?.checked);
      const runScalePct = Number(document.getElementById("cadOutputScalePct")?.value || 100);
      const runScaleFactor = Number.isFinite(runScalePct) && runScalePct >= 5 && runScalePct <= 2000
        ? Number((runScalePct / 100).toFixed(6))
        : 1.0;
      const payload = {
        scan_id: sid,
        part_name: document.getElementById("cadPartName").value.trim() || undefined,
        material: document.getElementById("cadMaterial").value || "PETG",
        notes: (typeof projectNotesValue === "function" ? projectNotesValue() : document.getElementById("cadNotes").value).trim() || undefined,
        real_measurement_mm: measRaw ? Number(measRaw) : undefined,
        scale_confirmed: confirmScale || Boolean(measRaw),
        output_scale: runScaleFactor,
        cad_adapter: selectedCadAdapter,
        ai_provider: document.getElementById("cadAiProvider").value,
        model: document.getElementById("cadAiModel").value.trim() || undefined,
        require_review: Boolean(document.getElementById("cadRequireReview")?.checked ?? true),
        include_scan_photos: true,
        scan_photo_count: Number(typeof studioDefaults !== "undefined" ? (studioDefaults?.default_cad_scan_photo_count || 8) : 8),
        max_attempts: maxAttempts,
        cad_context: ctxResult.cadContext,
      };
      const res = await projectFetch("/api/cad-agent/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (handleCadAgentForbidden(res)) return;
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        if (!handleCheckpointBlockedResponse(res, err)) {
          showToast("Mesh → CAD job failed", err.detail || res.statusText, "error");
        }
        return;
      }
      cadContinuationClearedJobId = null;
      cadContinuationUserPicked = false;
      const out = await res.json();
      if (out.job) renderCadJobDetail(out.job);
      const jid = out.job_id || out.job?.id;
      if (typeof announceRunBrief === "function") announceRunBrief("AI Mesh → CAD", { runKey: jid || "" });
      await fetchCadAgentStatus();
      if (jid) await selectCadAgentJob(jid);
      if (typeof setTimeout === "function") setTimeout(() => syncCadContinuationBar(), 0);
      showToast("AI Mesh → CAD Started", `Job ${jid || ""} queued with ${payload.ai_provider} → ${payload.cad_adapter}.`, "ok");
    }));

    // Interactive reply to a waiting T3 Code CAD thread
    document.getElementById("btnSendCadReply")?.addEventListener("click", async () => {
      const inp = document.getElementById("cadReplyInput");
      const msg = (inp?.value || "").trim();
      if (!msg || !activeCadJobId) return;
      const res = await projectFetch(`/api/cad-agent/jobs/${encodeURIComponent(activeCadJobId)}/reply`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: msg }),
      });
      if (handleCadAgentForbidden(res)) return;
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Reply failed", err.detail || res.statusText, "error");
        return;
      }
      inp.value = "";
      const out = await res.json();
      if (out.job) renderCadJobDetail(out.job);
      showToast("Reply sent to agent", "Agent resumed working on your CAD model.", "ok");
    });

    /** Show a render in the CAD preview. Polling repeats this call, so the image only reloads when it changed. */
    function setCadPreviewImage(url, label, version) {
      const compImg = document.getElementById("cadComparisonPreviewImg");
      const shown = `${url}|${version}`;
      if (compImg.dataset.shown !== shown) {
        compImg.dataset.shown = shown;
        compImg.src = cacheBustUrl(url);
      }
      compImg.onclick = () => openLightbox(compImg.src, label);
    }

    // Cancel an active CAD agent job cleanly
    document.getElementById("btnCancelCadJob")?.addEventListener("click", async () => {
      if (!activeCadJobId) return;
      const res = await projectFetch(`/api/cad-agent/jobs/${encodeURIComponent(activeCadJobId)}/cancel`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (handleCadAgentForbidden(res)) return;
      if (res.ok) {
        const out = await res.json();
        if (out.job) renderCadJobDetail(out.job);
        showToast("Cancel requested", "Stopping active CAD Agent job…", "warn");
      }
    });

    // =========================================================================
    // In-App Visual Annotation & Change-Request Studio (Canvas Markup -> 3D Coords)
    // =========================================================================
    const cadAnnState = {
      job: null,
      baseImg: null,
      baseName: "",
      baseUrl: "",
      saved: false, // the marks and notes on screen were already sent
      inkColor: "#ff1e2d",
      penWidth: 6,
      strokes: [],
      drawing: false,
      curStroke: null,
      lastPrompt: "",
    };

    const CAD_PIN_INK = "#04131f";

    /** A click or tap, rather than something drawn. A finger always moves a little. */
    function isCadAnnotatePin(st) {
      const span = (axis) => {
        const v = st.pts.map(p => p[axis]);
        return Math.max(...v) - Math.min(...v);
      };
      return st.pts.length === 1 || Math.max(span(0), span(1)) < st.width * 1.5;
    }

    function drawCadAnnotatePin(ctx, st, number, scale) {
      const [x, y] = st.pts[0];
      const radius = Math.max(13 * scale, st.width * 1.6);
      ctx.beginPath();
      ctx.arc(x, y, radius, 0, Math.PI * 2);
      ctx.fillStyle = st.color;
      ctx.fill();
      ctx.lineWidth = Math.max(2, 2 * scale);
      ctx.strokeStyle = CAD_PIN_INK;
      ctx.stroke();
      ctx.fillStyle = CAD_PIN_INK;
      ctx.font = `800 ${Math.round(radius * 1.25)}px system-ui, sans-serif`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(String(number), x, y);
    }

    const cadAnnotateScale = () => Math.max(1, document.getElementById("cadAnnotateCanvas").width / 1000);

    function redrawCadAnnotateCanvas() {
      const canvas = document.getElementById("cadAnnotateCanvas");
      if (!canvas) return;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      if (cadAnnState.baseImg) {
        ctx.drawImage(cadAnnState.baseImg, 0, 0, canvas.width, canvas.height);
      }
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      const scale = cadAnnotateScale();
      for (const [i, st] of cadAnnState.strokes.entries()) {
        if (isCadAnnotatePin(st)) {
          drawCadAnnotatePin(ctx, st, i + 1, scale);
          continue;
        }
        ctx.strokeStyle = st.color;
        ctx.lineWidth = st.width;
        ctx.beginPath();
        ctx.moveTo(st.pts[0][0], st.pts[0][1]);
        for (let i = 1; i < st.pts.length; i++) {
          ctx.lineTo(st.pts[i][0], st.pts[i][1]);
        }
        ctx.stroke();
      }
    }

    function resetCadAnnotateCanvas() {
      const canvas = document.getElementById("cadAnnotateCanvas");
      canvas.width = 1200;
      canvas.height = 900;
      Object.assign(cadAnnState, { baseImg: null, baseName: "", baseUrl: "", strokes: [], drawing: false, curStroke: null });
      redrawCadAnnotateCanvas();
    }

    function loadCadAnnotateRender(url, name) {
      const canvas = document.getElementById("cadAnnotateCanvas");
      const hint = document.getElementById("cadAnnotateHint");
      if (!canvas || !url) return;
      resetCadAnnotateCanvas();
      cadAnnState.baseUrl = url;
      if (hint) hint.textContent = `Loading ${name || "render"}…`;
      const img = new Image();
      img.crossOrigin = "anonymous";
      img.onload = () => {
        if (cadAnnState.baseUrl !== url) return; // another render or job was opened meanwhile
        canvas.width = img.naturalWidth || 1200;
        canvas.height = img.naturalHeight || 900;
        cadAnnState.baseImg = img;
        cadAnnState.baseName = name || "";
        redrawCadAnnotateCanvas();
        if (hint) hint.textContent = `${name || "Render"} (${canvas.width}×${canvas.height} px)`;
      };
      img.onerror = () => {
        if (cadAnnState.baseUrl === url && hint) hint.textContent = "Could not load render image.";
      };
      img.src = cacheBustUrl(url);
    }

    function openCadAnnotateModal(job, opts) {
      const targetJob = job || activeCadJobObj;
      if (!targetJob || !targetJob.id) {
        showToast("No CAD Job Selected", "Run or select a Mesh → CAD job first to annotate its renders.", "warn");
        return;
      }
      const sameJob = cadAnnState.job?.id === targetJob.id;
      cadAnnState.job = targetJob;
      cadAnnState.lastPrompt = "";
      cadAnnState.saved = false;
      resetCadAnnotateCanvas();

      const modal = document.getElementById("cadAnnotateModal");
      const sel = document.getElementById("cadAnnotateImageSelect");
      const badge = document.getElementById("cadAnnotateJobBadge");
      const notesEl = document.getElementById("cadAnnotateNotes");
      const resBox = document.getElementById("cadAnnotateResultBox");
      const copyBtn = document.getElementById("btnCopyChangePrompt");
      if (!modal || !sel) return;

      if (badge) badge.textContent = targetJob.part_name || targetJob.id;
      const prefillNotes = opts && typeof opts.prefillNotes === "string" ? opts.prefillNotes.trim() : "";
      if (notesEl) {
        if (prefillNotes) {
          if (!sameJob) notesEl.value = "";
          if (!notesEl.value.trim()) notesEl.value = prefillNotes;
        } else {
          notesEl.value = "";
        }
      }
      if (resBox) { resBox.style.display = "none"; resBox.replaceChildren(); }
      if (copyBtn) copyBtn.style.display = "none";

      const artList = Array.isArray(targetJob.artifacts) ? targetJob.artifacts : [];
      const cleanPngs = artList.filter(a => {
        const n = String(a.name || "").toLowerCase();
        return n.endsWith(".png") && !n.includes("_indexed.png") && !n.startsWith("annotated_markup_");
      });
      const pngArts = cleanPngs.length
        ? cleanPngs
        : artList.filter(a => {
            const n = String(a.name || "").toLowerCase();
            return n.endsWith(".png") && !n.includes("_indexed.png");
          });
      // Prioritize clean CAD renders & multi-view sheets with .camera.json 3D unprojection support first
      const rankPng = (name) => {
        const n = String(name || "").toLowerCase();
        if (n === "rebuilt_cad_mm_corners.png") return 0;
        if (n === "rebuilt_cad_mm_views.png") return 1;
        if (n === "rebuilt_cad_mm_sheet.png") return 2;
        if (n === "rebuilt_cad_mm_hero.png") return 3;
        if (n === "cad_vs_scan_views.png") return 4;
        if (n === "cad_vs_scan_compare.png") return 5;
        if (n === "comparison_views.png") return 6;
        if (n.startsWith("annotated_markup_")) return 9;
        return 7;
      };
      pngArts.sort((a, b) => rankPng(a.name) - rankPng(b.name));
      if (!pngArts.length && targetJob.analysis?.comparison_png_url) {
        pngArts.push({ name: "comparison_views.png", url: targetJob.analysis.comparison_png_url });
      }
      const submitBtn = document.getElementById("btnSubmitCadAnnotation");
      if (submitBtn) {
        const provLabel = targetJob.model
          ? `${targetJob.ai_provider || "AI Agent"} (${targetJob.model})`
          : (targetJob.ai_provider || "AI Agent");
        submitBtn.textContent = (targetJob.ai_provider && targetJob.ai_provider !== "external_agent")
          ? `✨ Send Changes to ${provLabel}`
          : "✨ Send Annotated Changes to AI Agent";
      }
      sel.replaceChildren();
      pngArts.forEach(a => {
        const opt = document.createElement("option");
        opt.value = a.url;
        opt.dataset.name = a.name;
        opt.textContent = a.name;
        sel.appendChild(opt);
      });
      const preferredName = opts && typeof opts.preferredImage === "string" ? opts.preferredImage.toLowerCase() : "";
      const initialArt = (preferredName && pngArts.find(a => String(a.name || "").toLowerCase() === preferredName))
        || pngArts[0]
        || null;
      if (initialArt) sel.value = initialArt.url;
      openModal(modal, requestCloseCadAnnotate);
      if (initialArt) {
        loadCadAnnotateRender(initialArt.url, initialArt.name);
      } else {
        document.getElementById("cadAnnotateHint").textContent = "This job has no render yet. You can still describe the change.";
      }
    }

    function closeCadAnnotateModal() {
      closeModal(document.getElementById("cadAnnotateModal"));
    }

    /** Close, but ask first if marks or notes would be lost. */
    function requestCloseCadAnnotate() {
      const unsent = !cadAnnState.saved
        && (cadAnnState.strokes.length > 0 || document.getElementById("cadAnnotateNotes").value.trim() !== "");
      if (unsent && !window.confirm("Discard your marks and notes? They have not been sent.")) return;
      closeCadAnnotateModal();
    }

    document.getElementById("btnOpenAnnotateFromPreview")?.addEventListener("click", () => openCadAnnotateModal(activeCadJobObj));
    document.getElementById("btnCloseCadAnnotate")?.addEventListener("click", requestCloseCadAnnotate);
    document.getElementById("cadAnnotateModal")?.addEventListener("click", (e) => {
      if (e.target && e.target.id === "cadAnnotateModal") requestCloseCadAnnotate();
    });
    document.getElementById("cadAnnotateNotes").addEventListener("input", () => { cadAnnState.saved = false; });
    document.getElementById("cadAnnotateImageSelect")?.addEventListener("change", (e) => {
      const sel = e.currentTarget;
      const opt = sel.options[sel.selectedIndex];
      if (!opt) return;
      if (cadAnnState.strokes.length && !cadAnnState.saved && !window.confirm("Switch to another render? Your marks on this one will be removed.")) {
        sel.value = cadAnnState.baseUrl;
        return;
      }
      loadCadAnnotateRender(opt.value, opt.dataset.name || opt.textContent);
    });
    document.querySelectorAll(".cad-ink-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".cad-ink-btn").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        cadAnnState.inkColor = btn.dataset.ink || "#ff1e2d";
      });
    });
    document.getElementById("cadAnnotateWidth")?.addEventListener("input", (e) => {
      cadAnnState.penWidth = Math.max(2, Number(e.currentTarget.value) || 6);
    });
    document.getElementById("btnCadAnnotateUndo")?.addEventListener("click", () => {
      cadAnnState.strokes.pop();
      redrawCadAnnotateCanvas();
    });
    document.getElementById("btnCadAnnotateClear")?.addEventListener("click", () => {
      cadAnnState.strokes = [];
      redrawCadAnnotateCanvas();
    });

    (function initCadAnnotateCanvasEvents() {
      const canvas = document.getElementById("cadAnnotateCanvas");
      if (!canvas) return;
      const getPt = (ev) => {
        const rect = canvas.getBoundingClientRect();
        const scaleX = canvas.width / Math.max(1, rect.width);
        const scaleY = canvas.height / Math.max(1, rect.height);
        return [(ev.clientX - rect.left) * scaleX, (ev.clientY - rect.top) * scaleY];
      };
      canvas.addEventListener("pointerdown", (ev) => {
        if (!cadAnnState.baseImg) return;
        ev.preventDefault();
        canvas.setPointerCapture(ev.pointerId);
        cadAnnState.drawing = true;
        const pt = getPt(ev);
        cadAnnState.curStroke = {
          color: cadAnnState.inkColor,
          width: Math.max(3, Math.round(cadAnnState.penWidth * cadAnnotateScale())),
          pts: [pt],
        };
        cadAnnState.strokes.push(cadAnnState.curStroke);
        cadAnnState.saved = false;
        redrawCadAnnotateCanvas();
      });
      canvas.addEventListener("pointermove", (ev) => {
        if (!cadAnnState.drawing || !cadAnnState.curStroke) return;
        ev.preventDefault();
        cadAnnState.curStroke.pts.push(getPt(ev));
        redrawCadAnnotateCanvas();
      });
      const endStroke = () => {
        cadAnnState.drawing = false;
        cadAnnState.curStroke = null;
      };
      canvas.addEventListener("pointerup", endStroke);
      canvas.addEventListener("pointercancel", endStroke);
    })();

    document.getElementById("btnCopyChangePrompt")?.addEventListener("click", async () => {
      if (!cadAnnState.lastPrompt) return;
      try {
        await navigator.clipboard.writeText(cadAnnState.lastPrompt);
        showToast("Copied Revision Prompt", "Paste into your AI CAD agent to apply your annotated edits.", "ok");
      } catch (_) {}
    });

    document.getElementById("btnSubmitCadAnnotation")?.addEventListener("click", (e) => withButtonBusy(e.currentTarget, "Sending…", async () => {
      const job = cadAnnState.job || activeCadJobObj;
      if (!job || !job.id) return;
      const notes = (document.getElementById("cadAnnotateNotes")?.value || "").trim();
      const canvas = document.getElementById("cadAnnotateCanvas");
      const hasMarks = cadAnnState.strokes.length > 0;
      if (!notes && !hasMarks) {
        showToast("Add a Mark or Note", "Circle an area on the render and/or type the change you want.", "warn");
        return;
      }
      // The server numbers marks by position, so tell the AI which pin carries which number in the notes
      const pins = cadAnnState.strokes.flatMap((st, i) => isCadAnnotatePin(st)
        ? [`Pin #${i + 1} on the picture is the dot at px [${st.pts[0].map(Math.round).join(", ")}].`] : []);
      const payload = {
        base_image: cadAnnState.baseName || "",
        instructions: [notes, pins.join("\n")].filter(Boolean).join("\n\n"),
        annotated_png_base64: (hasMarks && canvas && canvas.width > 0) ? canvas.toDataURL("image/png") : "",
      };
      const res = await projectFetch(`/api/cad-agent/jobs/${encodeURIComponent(job.id)}/request-changes`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (handleCadAgentForbidden(res)) return;
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Change Request Failed", err.detail || res.statusText, "error");
        return;
      }
      const out = await res.json();
      cadAnnState.lastPrompt = out.change_prompt || "";
      cadAnnState.saved = true;
      const nCallouts = Number(out.markup_report?.callout_count || 0);
      const resBox = document.getElementById("cadAnnotateResultBox");
      const copyBtn = document.getElementById("btnCopyChangePrompt");
      if (out.job) renderCadJobDetail(out.job);

      if (out.mode === "live_t3" || out.mode === "live_direct" || out.mode === "live_cli") {
        closeCadAnnotateModal();
        const targetLabel = out.provider_label || job.ai_provider || "AI CAD Agent";
        showToast(
          `Revision #${out.revision || 1} Sent to ${targetLabel}`,
          `Detected ${nCallouts} visual callout(s) — waiting for ${targetLabel} to return the revised part…`,
          "ok",
          6000
        );
        document.getElementById("cadLiveBanner")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
        await selectCadAgentJob(job.id);
      } else {
        if (resBox) {
          resBox.style.display = "block";
          const reason = out.handoff_reason || "Copy the grounded revision prompt below and paste it into your external AI CAD agent.";
          const needsExecConsent = /1-Click Agent Execution is OFF/i.test(reason) && cadAgentStatus?.code_exec_source !== "env_disabled";
          resBox.innerHTML = `<b>Saved Revision #${escHtml(String(out.revision || 1))}</b> (${nCallouts} callout circle(s) detected &amp; saved to job artifacts). ${escHtml(reason)}`
            + (needsExecConsent ? `<div style="margin-top:8px;"><button type="button" id="btnAnnotateEnableAndSend" class="sm emerald">✓ Allow Local Agent Runs &amp; Send Now</button></div>` : "");
          if (needsExecConsent) {
            document.getElementById("btnAnnotateEnableAndSend")?.addEventListener("click", async (ev) => {
              await grantLocalAgentExecConsent(ev.currentTarget);
              if (cadAgentStatus?.code_exec_enabled) {
                document.getElementById("btnSubmitCadAnnotation")?.click();
              }
            });
          }
        }
        if (copyBtn) copyBtn.style.display = "inline-flex";
        showToast("Annotated Revision Saved", `Detected ${nCallouts} visual callout(s) — ${out.handoff_reason || "ready for agent handoff."}`, "ok");
      }
    }));

    // Direct 3D Mesh Import (.obj / .stl / .ply / .3mf) from Tab 1 or Tab 2
    async function handleImportExistingMesh(file) {
      if (!file) return;
      closeOnboardingModal(true);
      let baseName = file.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ").trim() || "Imported Scan";
      if (/^[0-9a-f\s]{28,}/i.test(baseName) || baseName.length > 42) {
        baseName = "Imported 3D Scan";
      }
      showToast("Importing 3D Mesh…", `Uploading ${file.name} (auto-checking meter→mm scale)…`, "info", 4000);
      try {
        // An imported mesh is its own project
        if (!await createProject(baseName)) return;

        const fd = new FormData();
        fd.append("file", file, file.name);
        fd.append("auto_scale_meters", "true");
        const impRes = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/import-mesh`, {
          method: "POST",
          body: fd,
        });
        if (!impRes.ok) {
          const err = await impRes.json().catch(() => ({ detail: impRes.statusText }));
          throw new Error(err.detail || `HTTP ${impRes.status}`);
        }
        const out = await impRes.json();
        await refreshProject();
        if (out.stl_url) loadSTLIntoViewer(out.stl_url);

        const d = out.metrology?.dimensions_mm;
        const dimTxt = d ? `${d.x} × ${d.y} × ${d.z} mm` : "Ready";
        const scaleNote = out.auto_scaled_from_meters ? " (auto-scaled m → mm ×1000)" : "";
        showToast("3D Mesh Imported ✓", `${file.name} → ${dimTxt}${scaleNote}`, "ok", 6000);
      } catch (err) {
        if (err instanceof ProjectChanged) return;
        showToast("Mesh import failed", err.message || String(err), "error", 6000);
      }
    }

    const fileInputMesh = document.getElementById("fileInputMesh");
    document.getElementById("btnImportMeshScan")?.addEventListener("click", () => fileInputMesh?.click());
    document.getElementById("btnImportMeshCad")?.addEventListener("click", () => fileInputMesh?.click());
    document.getElementById("btnOnboardImportMesh")?.addEventListener("click", () => {
      closeOnboardingModal(true);
      fileInputMesh?.click();
    });
    fileInputMesh?.addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      e.target.value = "";
      if (f) await handleImportExistingMesh(f);
    });

    function renderReferencePhotoStatus(count, sheetUrl) {
      document.getElementById("cadRefPhotosStatus").innerHTML = count
        ? `<span style="color:var(--green);font-weight:700;">✓ ${count} reference photo(s) attached</span>${sheetUrl ? ` · <a href="${escHtml(sheetUrl)}" target="_blank" style="color:var(--cyan);">View Contact Sheet ↗</a>` : ""}`
        : "No reference photos attached (optional — AI reads geometry straight from the scan).";
    }

    // Attach optional reference photos to the open project
    const fileInputRefPhotos = document.getElementById("fileInputRefPhotos");
    document.getElementById("btnAttachRefPhotos")?.addEventListener("click", () => fileInputRefPhotos?.click());
    fileInputRefPhotos?.addEventListener("change", async (e) => {
      const files = Array.from(e.target.files || []);
      e.target.value = "";
      if (!files.length) return;
      const sid = currentSession?.id;
      if (!sid) return;
      const fd = new FormData();
      files.forEach(f => fd.append("files", f, f.name));
      try {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(sid)}/import-reference-photos`, {
          method: "POST",
          body: fd,
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const out = await res.json();
        renderReferencePhotoStatus(out.total_reference_photos, out.photos_sheet_url);
        showToast("Reference Photos Attached", `Packed ${out.total_reference_photos} reference photo(s) into contact sheet for AI CAD.`, "ok");
      } catch (err) {
        if (err instanceof ProjectChanged) return;
        showToast("Photo upload failed", err.message || String(err), "error");
      }
    });

    // Sync workflow preferences (default next step, independent review gate & Studio Defaults)
    async function loadWorkflowPreferences() {
      try {
        const res = await fetch("/api/workflow/preferences");
        if (!res.ok) return;
        const p = await res.json();
        studioDefaults = normalizeStudioDefaults(p);
        const obNext = document.getElementById("onboardDefaultNextStep");
        if (obNext && studioDefaults.default_next_step) obNext.value = studioDefaults.default_next_step;
        const obRev = document.getElementById("onboardRequireReview");
        const cadRev = document.getElementById("cadRequireReview");
        if (obRev) obRev.checked = Boolean(studioDefaults.require_independent_review);
        if (cadRev && !currentSession?.auto_pipeline) cadRev.checked = Boolean(studioDefaults.require_independent_review);
        if (!currentSession) {
          hydrateStudioDefaultsToForm({ preserveCadContext: cadContextDirty });
        } else {
          hydrateProjectBriefFromSession(currentSession, { switchedSession: false });
          renderAutopilotUI(currentSession);
        }
        syncSaveAsDefaultButton();
        if (preflightModalRef) preflightModalRef.refresh();
      } catch (_) {}
    }
    /** POST settings. Returns why they were not saved, or null when they were. */
    async function postSettings(url, body) {
      try {
        const res = await fetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (res.ok) return null;
        if (res.status === 401 || res.status === 403) return "Sign in under Connections, or open Studio on the Mac it runs on.";
        const err = await res.json().catch(() => ({}));
        return typeof err.detail === "string" ? err.detail : `Studio answered HTTP ${res.status}.`;
      } catch (_) {
        return "Studio could not be reached.";
      }
    }
    async function saveWorkflowPreferences(patch) {
      try {
        const res = await fetch("/api/workflow/preferences", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(patch),
        });
        if (!res.ok) {
          const problem =
            res.status === 401 || res.status === 403
              ? "Sign in under Connections, or open Studio on the Mac it runs on."
              : (await res.json().catch(() => ({}))).detail || `Studio answered HTTP ${res.status}.`;
          showToast("Preferences were not saved", typeof problem === "string" ? problem : `HTTP ${res.status}`, "error", 7000);
          return false;
        }
        const updated = await res.json().catch(() => null);
        studioDefaults = normalizeStudioDefaults(
          updated && typeof updated === "object" ? { ...studioDefaults, ...patch, ...updated } : { ...studioDefaults, ...patch }
        );
        const obNext = document.getElementById("onboardDefaultNextStep");
        if (obNext && studioDefaults.default_next_step) obNext.value = studioDefaults.default_next_step;
        const obRev = document.getElementById("onboardRequireReview");
        if (obRev) obRev.checked = Boolean(studioDefaults.require_independent_review);
        syncSaveAsDefaultButton();
        if (currentSession) renderAutopilotUI(currentSession);
        if (preflightModalRef) preflightModalRef.refresh();
        return true;
      } catch (_) {
        showToast("Preferences were not saved", "Studio could not be reached.", "error", 7000);
        return false;
      }
    }
    document.getElementById("onboardDefaultNextStep")?.addEventListener("change", (e) => {
      saveWorkflowPreferences({ default_next_step: e.target.value });
    });
    document.getElementById("onboardRequireReview")?.addEventListener("change", (e) => {
      const val = Boolean(e.target.checked);
      const cadRev = document.getElementById("cadRequireReview");
      if (cadRev) cadRev.checked = val;
      saveWorkflowPreferences({ require_independent_review: val });
      onCadBriefFormChanged();
    });
    document.getElementById("cadRequireReview")?.addEventListener("change", (e) => {
      const val = Boolean(e.target.checked);
      const obRev = document.getElementById("onboardRequireReview");
      if (obRev) obRev.checked = val;
      saveWorkflowPreferences({ require_independent_review: val });
      onCadBriefFormChanged();
    });
    ["cadMaterial", "cadConfirmScale1to1"].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", () => onCadBriefFormChanged());
    });
    document.getElementById("cadNotes")?.addEventListener("input", () => onCadBriefFormChanged());
    loadWorkflowPreferences();

    function renderHostResourcePill(hostResources) {
      const pill = document.getElementById("hostResourcePill");
      if (!pill) return;
      const formatted = formatHostResourcePill(hostResources);
      pill.hidden = !formatted.visible;
      pill.className = formatted.cls;
      pill.textContent = formatted.text;
    }

    function renderHostResourceRefresh() {
      if (!authSignedIn || document.visibilityState !== "visible") return;
      fetch("/api/system")
        .then((res) => (res.ok ? res.json() : null))
        .then((sys) => {
          if (sys?.host_resources) renderHostResourcePill(sys.host_resources);
        })
        .catch(() => {});
    }

    // -----------------------------------------------------------------------
    // Boot
    // -----------------------------------------------------------------------
    async function boot() {
      loadThreeAsync();
      fetchPublicConfig();
      try {
        const sysResp = await fetch("/api/system");
        if (sysResp.status === 401) {
          authSignedIn = false;
          await fetchPublicConfig();
          openConnectionsModal();
          document.getElementById("connAuthDrawer").open = true;
          showToast("Authentication required", "Enter ORBITSCAN_API_TOKEN in Connections to sign in.", "warn", 6000);
          return;
        }
        authSignedIn = true;
        const sys = await sysResp.json();
        systemNetInfo = sys;
        if (typeof renderReconPolyImpact === "function") renderReconPolyImpact();
        renderHostResourcePill(sys.host_resources);
        const badge = document.getElementById("engineBadge");
        badge.className = "status-chip " + (sys.swift_engine_ready ? "ok" : "bad");
        badge.innerHTML = `<span class="dot-sm"></span>${sys.swift_engine_ready ? "GPU Ready" : "Swift Engine Missing"}`;
        // UX3: Surface COLMAP dense GPU/CUDA warning whenever COLMAP is selected on macOS/no-CUDA
        const syncColmapWarn = () => {
          const engSel = document.getElementById("reconEngine");
          const warnEl = document.getElementById("colmapDenseWarnBox");
          if (!engSel || !warnEl) return;
          const dw = sys.metrology_pro?.dense_warning;
          if (engSel.value === "colmap" && dw) {
            warnEl.textContent = "⚠ " + dw;
            warnEl.style.display = "block";
          } else {
            warnEl.style.display = "none";
          }
        };
        document.getElementById("reconEngine")?.addEventListener("change", syncColmapWarn);
        syncColmapWarn();
        syncTransportUI();
      } catch (err) {
        showToast("System check failed", err.message, "error");
      }

      // Honor deep links (#cad-agent, #extensions)
      const applyHashRoute = async () => {
        const h = (location.hash || "").replace(/^#/, "");
        if (h.startsWith("cad-agent")) {
          switchTab("cad-agent");
        } else if (h.startsWith("extensions")) {
          switchTab("extensions");
        }
      };
      window.addEventListener("hashchange", applyHashRoute);
      await applyHashRoute();

      await openCurrentOrLatestProject();
      await Promise.all([fetchPrinters(), fetchReconPresets(), fetchCadAgentStatus(), fetchExtensions().then(() => fetchPipelines()), fetchNotificationsConfig(), fetchRigStatusOnce()]);
      void printerConnectRef?.refreshConnections?.().then(() => printerConnectRef?.refreshDispatchStatus?.());
      connectRigEventsSSE();

      syncBrowserNotificationControls();
      syncOnboardingPrepHint();
      restoreScanMode();

      // Auto-open 3-step onboarding wizard once on first visit (persisted in localStorage)
      try {
        if (!localStorage.getItem("orbitscan_onboarded_v1") && !location.hash) {
          openOnboardingModal(1);
        }
      } catch (_) {}

      // Seamlessly sync active reconstruction progress when returning from another tab or after WS hiccup
      async function pollActiveReconstructionStatus() {
        if (!authSignedIn || !currentSession?.id || reconJobState.status !== "running") return;
        try {
          const sid = currentSession.id;
          const resp = await fetch(`/api/sessions/${encodeURIComponent(sid)}`);
          if (!resp.ok) return;
          const fresh = await resp.json();
          if (currentSession?.id !== sid) return;
          const prevStatus = reconJobState.status;
          if (fresh.reconstruction) renderJob(fresh.reconstruction);
          if (fresh.metrology && fresh.reconstruction?.status === "completed") {
            showNewMetrology(fresh.metrology);
            if (prevStatus === "running") {
              notifyReconOutcome("complete", fresh.reconstruction, fresh.metrology, sid);
            }
          }
        } catch (_) {}
      }

      document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "visible") {
          pollActiveReconstructionStatus();
        }
      });

      // Gentle background refresh when Mesh -> CAD or Extensions tab is open (only poll active/waiting jobs!)
      setInterval(() => {
        if (document.visibilityState !== "visible") return;
        renderHostResourceRefresh();
        if (activeTab === "extensions" && selectedExtId) {
          const ext = extensionsList.find(e => e.id === selectedExtId);
          if (ext?.connected) fetchExtensionJobs(selectedExtId);
        } else if (activeTab === "cad-agent" && activeCadJobId) {
          const st = String(lastDisplayedCadJob?.status || "").toLowerCase();
          if (["running", "waiting_input", "handoff_ready", "waiting_for_agent"].includes(st)) {
            selectCadAgentJob(activeCadJobId);
          }
        }
      }, 8000);

      // Lightweight 4s background USB-C & network interface refresh + active recon safety poll
      setInterval(() => {
        if (!authSignedIn) return;
        if (reconJobState.status === "running") {
          pollActiveReconstructionStatus();
        }
        if (document.visibilityState !== "visible") return;
        const connOpen = connectionsModal.classList.contains("show");
        const obStep3Open = onboardingModal.classList.contains("show") && onboardingStep === 3;
        if (activeTab === "scan" || connOpen || obStep3Open) {
          fetchSystemInfo();
        }
      }, 4000);
    }

    // =========================================================================
    // WAVE 5 CALM UX CONTROLLERS (§1 Caliper, §2 Heatmap, §3 Auto-Fallback, §5 Bench Wizard, §6 Guides Hub)
    // =========================================================================

    // §1 2-Point Caliper Scale Refinement Popover & Undo Scale
    let activeCaliperScalePayload = null;
    function closeCaliperScalePopover() {
      const pop = document.getElementById("caliperScalePopover");
      if (pop) pop.hidden = true;
      activeCaliperScalePayload = null;
    }

    function updateCaliperScalePreview() {
      const inp = document.getElementById("caliperTrueMmInput");
      const preview = document.getElementById("caliperScalePreview");
      const applyBtn = document.getElementById("btnApplyCaliperScale");
      if (!inp || !preview || !applyBtn || !activeCaliperScalePayload) return;
      const trueVal = Number(inp.value);
      const measured = Number(activeCaliperScalePayload.dist);
      if (!Number.isFinite(trueVal) || trueVal <= 0 || !Number.isFinite(measured) || measured < 0.1) {
        preview.textContent = "Enter the real caliper distance in millimeters.";
        preview.classList.remove("warn");
        applyBtn.disabled = true;
        return;
      }
      const factor = trueVal / measured;
      const pct = (factor - 1) * 100;
      const pctStr = `${pct >= 0 ? "+" : ""}${pct.toFixed(1)}%`;
      const dims = currentSession?.metrology?.dimensions_mm;
      const sizeTxt = dims
        ? ` · New size: ${(dims.x * factor).toFixed(1)} × ${(dims.y * factor).toFixed(1)} × ${(dims.z * factor).toFixed(1)} mm`
        : "";
      if (factor < 0.2 || factor > 5.0) {
        preview.textContent = `Large scale jump (×${factor.toFixed(2)}) — double-check mm vs cm before applying.`;
        preview.classList.add("warn");
      } else {
        preview.textContent = `Scale factor: ×${factor.toFixed(3)} (${pctStr})${sizeTxt}`;
        preview.classList.remove("warn");
      }
      applyBtn.disabled = false;
    }

    function openCaliperScalePopover(payload, initialTrueMm = "") {
      if (!payload || !Number.isFinite(payload.dist)) return;
      activeCaliperScalePayload = payload;
      const pop = document.getElementById("caliperScalePopover");
      const spanEl = document.getElementById("caliperMeasuredSpanVal");
      const inp = document.getElementById("caliperTrueMmInput");
      const derivedNote = document.getElementById("caliperScaleDerivedNote");
      if (!pop || !inp) return;
      if (spanEl) spanEl.textContent = `${payload.dist.toFixed(1)} mm`;
      const hasDerived = Boolean(currentSession?.cad_cleanup || currentSession?.dual_pass_stitch || currentSession?.cad_rebuild);
      if (derivedNote) derivedNote.hidden = !hasDerived;
      inp.value = initialTrueMm !== "" && initialTrueMm != null && Number.isFinite(Number(initialTrueMm)) && Number(initialTrueMm) > 0
        ? String(initialTrueMm)
        : "";
      pop.hidden = false;
      updateCaliperScalePreview();
      inp.focus();
    }

    async function applyCaliperTrueDistance(payload, trueVal, triggerBtn = null) {
      if (!currentSession || !payload) return;
      const val = Number(trueVal);
      if (!Number.isFinite(val) || val <= 0) return;
      const runApply = async () => {
        const sid = currentSession.id;
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(sid)}/rescale-caliper`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            point_a: payload.pointA,
            point_b: payload.pointB,
            true_distance_mm: val,
          }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Caliper scale failed", err.detail || `HTTP ${res.status}`, "error");
          return;
        }
        const out = await res.json();
        closeCaliperScalePopover();
        const badge = document.getElementById("rescaleCardBadge");
        if (badge) {
          badge.className = "badge b-pass";
          badge.textContent = "Calibrated (2-Pt Caliper)";
        }
        if (out.metrology?.dimensions_mm) showNewMetrology(out.metrology);
        else await refreshProject();
        const b = out.before_extents_mm;
        const a = out.after_extents_mm;
        const bodyTxt = b && a
          ? `${Number(b.x).toFixed(1)} × ${Number(b.y).toFixed(1)} × ${Number(b.z).toFixed(1)} mm → ${Number(a.x).toFixed(1)} × ${Number(a.y).toFixed(1)} × ${Number(a.z).toFixed(1)} mm`
          : "Mesh updated to 1:1 millimeter scale.";
        showToast(
          `Scale updated (×${Number(out.scale_factor || 1).toFixed(3)})`,
          bodyTxt,
          "ok",
          6000,
          out.can_undo
            ? {
                label: "Undo Scale",
                onClick: async () => {
                  const uRes = await projectFetch(`/api/sessions/${encodeURIComponent(sid)}/rescale-caliper/undo`, {
                    method: "POST",
                  });
                  if (uRes.ok) {
                    showToast("Scale restored", "Reverted to pre-caliper scale.", "info");
                    await refreshProject();
                  }
                },
              }
            : null
        );
      };
      if (triggerBtn) await withButtonBusy(triggerBtn, "Scaling…", runApply);
      else await runApply();
    }

    const caliperPopoverEl = document.getElementById("caliperScalePopover");
    caliperPopoverEl?.addEventListener("pointerdown", (e) => e.stopPropagation());
    caliperPopoverEl?.addEventListener("click", (e) => e.stopPropagation());
    document.getElementById("caliperTrueMmInput")?.addEventListener("input", updateCaliperScalePreview);
    document.getElementById("caliperTrueMmInput")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        const btn = document.getElementById("btnApplyCaliperScale");
        if (btn && !btn.disabled) btn.click();
      }
    });
    document.getElementById("btnCancelCaliperScale")?.addEventListener("click", closeCaliperScalePopover);
    document.getElementById("btnApplyCaliperScale")?.addEventListener("click", (e) =>
      applyCaliperTrueDistance(
        activeCaliperScalePayload,
        document.getElementById("caliperTrueMmInput")?.value,
        e.currentTarget
      )
    );

    // §2 3D Signed Deviation Heatmap Controller
    let cadHeatmapMeta = null;
    let cadHeatmapDataCache = null;
    let cadHeatmapTolMm = 0.5;
    let cadHeatmapSectionAxis = "off";
    let cadHeatmapSectionFrac = 0.5;
    let cadHeatmapSectionFlip = false;
    let cadHeatmapSelectedSample = null;

    function resetCadHeatmapUi() {
      cadHeatmapMeta = null;
      cadHeatmapDataCache = null;
      cadHeatmapSelectedSample = null;
      cadViewport.clearHeatmap();
      const btn = document.getElementById("btnCadHeatmapToggle");
      if (btn) {
        btn.disabled = true;
        btn.classList.remove("active");
        btn.setAttribute("aria-pressed", "false");
        btn.title = "Available after CAD comparison finishes";
      }
      const strip = document.getElementById("cadHeatmapControls");
      if (strip) strip.hidden = true;
      const hoverPill = document.getElementById("cadHeatmapHoverPill");
      if (hoverPill) hoverPill.hidden = true;
      const fixChip = document.getElementById("cadHeatmapFixChip");
      if (fixChip) fixChip.hidden = true;
    }

    function syncHeatmapTolLabels(tolMm) {
      cadHeatmapTolMm = Math.max(0.1, Math.min(2.0, Number(tolMm) || 0.5));
      const t2 = (cadHeatmapTolMm * 2).toFixed(2);
      const t1 = cadHeatmapTolMm.toFixed(2);
      const readout = document.getElementById("cadTolBandReadout");
      if (readout) readout.textContent = `±${t1} mm band`;
      const tMin = document.getElementById("cadHmTickMin");
      if (tMin) tMin.textContent = `-${t2} mm (CAD inside)`;
      const tMid = document.getElementById("cadHmTickMid");
      if (tMid) tMid.textContent = `±${t1} mm (Within band)`;
      const tMax = document.getElementById("cadHmTickMax");
      if (tMax) tMax.textContent = `+${t2} mm (CAD proud)`;
      const slider = document.getElementById("cadTolSlider");
      if (slider) slider.value = t1;
      document.querySelectorAll("#cadTolPresetGroup button[data-tol]").forEach((b) => {
        const match = Math.abs(Number(b.dataset.tol) - cadHeatmapTolMm) < 0.01;
        b.classList.toggle("active", match);
        b.setAttribute("aria-pressed", match ? "true" : "false");
      });
      cadViewport.setHeatmapTolerance(cadHeatmapTolMm);
    }

    function handleCadHeatmapHover(sample) {
      const pill = document.getElementById("cadHeatmapHoverPill");
      if (!pill) return;
      if (!sample || !cadViewport.isHeatmapActive()) {
        pill.hidden = true;
        return;
      }
      const info = formatDeviationHover(sample.signedMm, cadHeatmapTolMm, sample.faceLabel);
      pill.style.borderLeftColor = info.borderColor;
      pill.textContent = info.fullText;
      pill.hidden = false;
    }

    function handleCadHeatmapPick(sample) {
      const chip = document.getElementById("cadHeatmapFixChip");
      const textEl = document.getElementById("cadHeatmapFixText");
      const fixBtn = document.getElementById("btnCadHeatmapFixArea");
      if (!chip || !textEl || !fixBtn || !sample) return;
      cadHeatmapSelectedSample = sample;
      const info = formatDeviationHover(sample.signedMm, cadHeatmapTolMm, sample.faceLabel);
      textEl.textContent = `${sample.faceLabel} face · ${info.signedText} (${info.statusText})`;
      fixBtn.className = info.outOfBand ? "sm amber" : "sm primary";
      chip.hidden = false;
    }

    function seedCadViewAlignmentFromMeta(meta) {
      const va = meta?.view_alignment;
      if (!meta?.available || !va || typeof va !== "object" || !currentSession?.id) return;
      const cad = currentCadModel(currentSession);
      if (!cad?.key) return;
      const scan = scanModel(currentSession);
      const scanKeyBase = scan?.key || scan?.url || "";
      const exactKey = cadViewAlignmentCacheKey(currentSession.id, cad.key, scanKeyBase);
      cadViewAlignmentCache.set(exactKey, va);
      if (scanKeyBase) cadViewAlignmentCache.set(cadViewAlignmentCacheKey(currentSession.id, cad.key, ""), va);
      applyPendingAlignmentCameraSync();
    }

    async function refreshCadHeatmapAvailability(job) {
      const btn = document.getElementById("btnCadHeatmapToggle");
      if (!btn || !currentSession?.id) return;
      const jobId = job?.id || activeCadJobId || "";
      const scanFileName = scanBasename(scanModel(currentSession));
      const qParts = [];
      if (jobId) qParts.push(`cad_job_id=${encodeURIComponent(jobId)}`);
      if (scanFileName) qParts.push(`scan_file=${encodeURIComponent(scanFileName)}`);
      const q = qParts.length ? `?${qParts.join("&")}` : "";
      try {
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/cad-deviation-mesh${q}`);
        if (!res.ok) return;
        const meta = await res.json();
        if (meta && meta.available) {
          cadHeatmapMeta = meta;
          seedCadViewAlignmentFromMeta(meta);
          if (cadViewport.isHeatmapActive() || cadViewport.hasScanGhost()) {
            const pct = cadViewport.isHeatmapActive()
              ? Number(document.getElementById("cadScanOpacitySlider")?.value ?? 35)
              : (studioShellRef?.getScanBlend?.() ?? 0);
            const plan = scanBlendPlan(pct);
            if (plan?.enabled) {
              cadViewport.setScanGhost(plan.url, { opacity: plan.opacity, preTransform: plan.preTransform });
            } else {
              cadViewport.setScanGhost("", { opacity: 0 });
            }
          }
          btn.disabled = false;
          btn.title = "Toggle 3D signed deviation heatmap overlay (H)";
        } else {
          resetCadHeatmapUi();
        }
      } catch (_) {}
    }

    async function toggleCadHeatmap(forceOn = null) {
      const btn = document.getElementById("btnCadHeatmapToggle");
      const strip = document.getElementById("cadHeatmapControls");
      if (!btn || !strip) return;
      const nextOn = forceOn === null ? !cadViewport.isHeatmapActive() : Boolean(forceOn);
      if (!nextOn) {
        cadViewport.clearHeatmap();
        btn.classList.remove("active");
        btn.setAttribute("aria-pressed", "false");
        strip.hidden = true;
        const hmHost = document.getElementById("studioStageHeatmapHost");
        if (hmHost) hmHost.hidden = true;
        const fixChip = document.getElementById("cadHeatmapFixChip");
        if (fixChip) fixChip.hidden = true;
        applyScanBlend();
        return;
      }
      if (!cadHeatmapMeta?.available || !currentSession?.id) {
        showToast("Heatmap unavailable", "Available after CAD comparison finishes.", "info");
        return;
      }
      try {
        if (!cadHeatmapDataCache || cadHeatmapDataCache.meshHash !== cadHeatmapMeta.mesh_hash) {
          const [gRes, vRes] = await Promise.all([
            projectFetch(cadHeatmapMeta.mesh_url),
            projectFetch(cadHeatmapMeta.deviations_url),
          ]);
          if (!gRes.ok || !vRes.ok) throw new Error("Failed to load binary deviation mesh");
          const geomHash = gRes.headers.get("X-OrbitScan-Mesh-Hash") || "";
          const valuesHash = vRes.headers.get("X-OrbitScan-Mesh-Hash") || "";
          const [gBuf, vBuf] = await Promise.all([gRes.arrayBuffer(), vRes.arrayBuffer()]);
          cadHeatmapDataCache = parseDeviationBinary(gBuf, vBuf, {
            geomHash,
            valuesHash,
            expectedHash: cadHeatmapMeta.mesh_hash || "",
          });
        }
        const prevMode = viewerModelMode;
        viewerModelMode = "cad";
        document.getElementById("btnViewCadModel")?.classList.add("active");
        document.getElementById("btnViewScanModel")?.classList.remove("active");
        cadViewport.setHeatmapData({
          ...cadHeatmapDataCache,
          tolMm: cadHeatmapTolMm,
          resetOrigin: prevMode !== "cad",
        });
        syncScanViewportRigOverlay(lastRigSnapshot, lastAutoScanState);
        seedCadViewAlignmentFromMeta(cadHeatmapMeta);
        const cadModel = currentCadModel(currentSession);
        const scanUrl = scanModel(currentSession)?.url;
        const opacitySlider = document.getElementById("cadScanOpacitySlider");
        const opacityValEl = document.getElementById("cadScanOpacityVal");
        const opacityPct = Number(opacitySlider?.value ?? 35);
        const ghostPlan = resolveHeatmapGhostOverlay(cadModel, scanUrl, opacityPct / 100);
        if (ghostPlan.enabled) {
          if (opacitySlider) {
            opacitySlider.disabled = false;
            opacitySlider.title = "Scan overlay opacity percent";
          }
          if (opacityValEl) opacityValEl.textContent = `${opacityPct}%`;
          cadViewport.setScanGhost(ghostPlan.url, {
            opacity: ghostPlan.opacity,
            preTransform: ghostPlan.preTransform,
          });
        } else {
          cadViewport.setScanGhost("", { opacity: 0 });
          if (opacitySlider) {
            opacitySlider.disabled = true;
            opacitySlider.title = ghostPlan.reason || "Scan overlay unavailable";
          }
          if (opacityValEl) opacityValEl.textContent = ghostPlan.reason || "Off";
        }
        btn.classList.add("active");
        btn.setAttribute("aria-pressed", "true");
        strip.hidden = false;
        const hmHost = document.getElementById("studioStageHeatmapHost");
        if (hmHost) hmHost.hidden = false;
        syncHeatmapTolLabels(cadHeatmapTolMm);
      } catch (err) {
        if (err instanceof ProjectChanged) return;
        showToast("Could not load deviation heatmap", String(err?.message || err), "error");
        toggleCadHeatmap(false);
      }
    }

    function scanBlendPlan(pct) {
      return resolveHeatmapGhostOverlay(currentCadModel(currentSession), scanModel(currentSession)?.url, pct / 100);
    }

    /** Lay the raw scan over the rebuilt CAD. On the heatmap this is the overlay the heatmap already has. */
    function applyScanBlend(pct = studioShellRef?.getScanBlend?.() ?? 0) {
      if (cadViewport.isHeatmapActive()) {
        const slider = document.getElementById("cadScanOpacitySlider");
        if (slider && arguments.length) {
          slider.value = String(pct);
          slider.dispatchEvent(new Event("input"));
        }
        return;
      }
      if (cadViewport.hasScanGhost()) {
        cadViewport.setScanGhostOpacity(pct / 100);
        return;
      }
      const plan = pct > 0 && currentSession && viewerModelMode !== "scan" ? scanBlendPlan(pct) : null;
      if (plan?.enabled) cadViewport.setScanGhost(plan.url, { opacity: plan.opacity, preTransform: plan.preTransform });
    }

    document.getElementById("btnCadHeatmapToggle")?.addEventListener("click", () => toggleCadHeatmap());
    document.querySelectorAll("#cadTolPresetGroup button[data-tol]").forEach((b) => {
      b.addEventListener("click", () => syncHeatmapTolLabels(Number(b.dataset.tol)));
    });
    document.getElementById("cadTolSlider")?.addEventListener("input", (e) => syncHeatmapTolLabels(Number(e.target.value)));
    document.getElementById("cadScanOpacitySlider")?.addEventListener("input", (e) => {
      const pct = Number(e.target.value);
      const valEl = document.getElementById("cadScanOpacityVal");
      if (valEl) valEl.textContent = `${pct}%`;
      cadViewport.setScanGhostOpacity(pct / 100);
    });
    document.querySelectorAll("#cadSectionGroup button[data-axis]").forEach((b) => {
      b.addEventListener("click", () => {
        cadHeatmapSectionAxis = b.dataset.axis || "off";
        document.querySelectorAll("#cadSectionGroup button[data-axis]").forEach((o) => {
          const act = o === b;
          o.classList.toggle("active", act);
          o.setAttribute("aria-pressed", act ? "true" : "false");
        });
        const posSlider = document.getElementById("cadSectionPosSlider");
        const flipBtn = document.getElementById("btnCadSectionFlip");
        const active = cadHeatmapSectionAxis !== "off";
        if (posSlider) posSlider.hidden = !active;
        if (flipBtn) flipBtn.hidden = !active;
        cadViewport.setSectionPlane(cadHeatmapSectionAxis, cadHeatmapSectionFrac, cadHeatmapSectionFlip);
      });
    });
    document.getElementById("cadSectionPosSlider")?.addEventListener("input", (e) => {
      cadHeatmapSectionFrac = Number(e.target.value) / 100;
      cadViewport.setSectionPlane(cadHeatmapSectionAxis, cadHeatmapSectionFrac, cadHeatmapSectionFlip);
    });
    document.getElementById("btnCadSectionFlip")?.addEventListener("click", () => {
      cadHeatmapSectionFlip = !cadHeatmapSectionFlip;
      cadViewport.setSectionPlane(cadHeatmapSectionAxis, cadHeatmapSectionFrac, cadHeatmapSectionFlip);
    });
    document.getElementById("btnCadHeatmapFixDismiss")?.addEventListener("click", () => {
      cadHeatmapSelectedSample = null;
      const chip = document.getElementById("cadHeatmapFixChip");
      if (chip) chip.hidden = true;
    });
    document.getElementById("btnCadHeatmapFixArea")?.addEventListener("click", () => {
      if (!cadHeatmapSelectedSample || !activeCadJobObj) return;
      const prompt = buildHeatmapFixPrompt(cadHeatmapSelectedSample);
      if (typeof openCadAnnotateModal === "function") {
        openCadAnnotateModal(activeCadJobObj, {
          preferredImage: "cad_vs_scan_views.png",
          prefillNotes: prompt,
        });
      }
    });

    // Output Scale (Pre-Run Selector + Instant Post-Build CAD Scale Bar)
    function _updatePreRunScalePreview() {
      const inp = document.getElementById("cadOutputScalePct");
      const out = document.getElementById("cadOutputScalePreview");
      if (!inp || !out) return;
      const pct = Math.max(5, Math.min(2000, Number(inp.value) || 100));
      document.querySelectorAll("#cadOutputScalePresetGroup button[data-scale-pct]").forEach((b) => {
        const act = Number(b.dataset.scalePct) === Math.round(pct);
        b.classList.toggle("active", act);
        b.setAttribute("aria-pressed", act ? "true" : "false");
      });
      const baseDims = currentSession?.metrology?.dimensions_mm || scanModel(currentSession)?.dims;
      if (baseDims && typeof baseDims.x === "number") {
        const s = pct / 100;
        out.textContent = `${Math.round(pct)}% → ${(baseDims.x * s).toFixed(1)} × ${(baseDims.y * s).toFixed(1)} × ${(baseDims.z * s).toFixed(1)} mm`;
      } else {
        out.textContent = Math.abs(pct - 100) < 0.1 ? "100% (1:1 scan size)" : `${Math.round(pct)}% of scan size`;
      }
    }
    document.querySelectorAll("#cadOutputScalePresetGroup button[data-scale-pct]").forEach((b) => {
      b.addEventListener("click", () => {
        const inp = document.getElementById("cadOutputScalePct");
        if (inp) inp.value = String(b.dataset.scalePct || "100");
        _updatePreRunScalePreview();
      });
    });
    document.getElementById("cadOutputScalePct")?.addEventListener("input", _updatePreRunScalePreview);

    function _cadBaseExtents(job) {
      if (job?.original_dimensions_mm && typeof job.original_dimensions_mm.x === "number") {
        return job.original_dimensions_mm;
      }
      const ext = job?.printability?.extents_mm;
      const s = Number(job?.output_scale || 1.0) || 1.0;
      if (ext && typeof ext.x === "number" && s > 0) {
        return { x: ext.x / s, y: ext.y / s, z: ext.z / s };
      }
      return null;
    }

    function _updateInstantScalePreview(job = activeCadJobObj) {
      const prev = document.getElementById("cadInstantScalePreview");
      const pctInp = document.getElementById("cadInstantScalePct");
      const mmInp = document.getElementById("cadInstantScaleTargetMm");
      if (!prev || !pctInp) return;
      const base = _cadBaseExtents(job);
      const tMm = Number(mmInp?.value || "");
      const pct = Number(pctInp.value) || 100;
      document.querySelectorAll("#cadInstantScalePresets button[data-scale-pct]").forEach((b) => {
        b.classList.toggle("active", !tMm && Number(b.dataset.scalePct) === Math.round(pct));
      });
      if (!base) {
        prev.textContent = "";
        return;
      }
      const maxBase = Math.max(base.x, base.y, base.z, 1e-6);
      const factor = Number.isFinite(tMm) && tMm > 0 ? tMm / maxBase : pct / 100;
      prev.textContent = `→ ${(base.x * factor).toFixed(1)} × ${(base.y * factor).toFixed(1)} × ${(base.z * factor).toFixed(1)} mm`;
    }

    function syncCadScaleControls(job) {
      const btn = document.getElementById("btnCadScaleToggle");
      const bar = document.getElementById("cadScaleBar");
      const pctInp = document.getElementById("cadInstantScalePct");
      const mmInp = document.getElementById("cadInstantScaleTargetMm");
      const undoBtn = document.getElementById("btnCadUndoScale");
      const noteEl = document.getElementById("cadScaleNote");
      const hasBuiltStl = Boolean(job && cadJobStlUrl(job) && !isCadJobBusy(job));
      if (btn) {
        btn.disabled = !hasBuiltStl;
        btn.title = hasBuiltStl
          ? "Scale the built CAD model instantly (without re-running AI)"
          : "Available after a CAD STL is built";
      }
      if (!hasBuiltStl && bar) {
        bar.hidden = true;
        btn?.classList.remove("active");
        btn?.setAttribute("aria-pressed", "false");
      }
      if (pctInp && job) {
        const s = Number(job.output_scale || 1.0) || 1.0;
        pctInp.value = String(Math.round(s * 100));
      }
      if (mmInp) mmInp.value = "";
      if (undoBtn) undoBtn.hidden = !(job && job.can_undo_scale);
      if (noteEl) {
        const note = job?.step_scale_note ? String(job.step_scale_note) : "";
        noteEl.textContent = note;
        noteEl.hidden = !note;
      }
      _updateInstantScalePreview(job);
      _updatePreRunScalePreview();
    }

    document.getElementById("btnCadScaleToggle")?.addEventListener("click", () => {
      const bar = document.getElementById("cadScaleBar");
      const btn = document.getElementById("btnCadScaleToggle");
      if (!bar || !btn || btn.disabled) return;
      const nextOpen = bar.hidden;
      bar.hidden = !nextOpen;
      btn.classList.toggle("active", nextOpen);
      btn.setAttribute("aria-pressed", nextOpen ? "true" : "false");
      if (nextOpen) _updateInstantScalePreview(activeCadJobObj);
    });
    document.querySelectorAll("#cadInstantScalePresets button[data-scale-pct]").forEach((b) => {
      b.addEventListener("click", () => {
        const pctInp = document.getElementById("cadInstantScalePct");
        const mmInp = document.getElementById("cadInstantScaleTargetMm");
        if (mmInp) mmInp.value = "";
        if (pctInp) pctInp.value = String(b.dataset.scalePct || "100");
        _updateInstantScalePreview(activeCadJobObj);
      });
    });
    document.getElementById("cadInstantScalePct")?.addEventListener("input", () => {
      const mmInp = document.getElementById("cadInstantScaleTargetMm");
      if (mmInp && mmInp.value) mmInp.value = "";
      _updateInstantScalePreview(activeCadJobObj);
    });
    document.getElementById("cadInstantScaleTargetMm")?.addEventListener("input", () => _updateInstantScalePreview(activeCadJobObj));

    async function _applyCadScaleRequest(url, body, btn, busyLabel) {
      if (!activeCadJobObj?.id) return;
      await withButtonBusy(btn, busyLabel, async () => {
        const res = await projectFetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body || {}),
        });
        if (handleCadAgentForbidden(res)) return;
        const out = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast("Could not scale CAD", out.detail || res.statusText, "error");
          return;
        }
        invalidateViewportMeshCache(`/api/sessions/${encodeURIComponent(currentSession?.id || "")}/`);
        invalidateViewportMeshCache(`/api/cad-agent/jobs/${encodeURIComponent(activeCadJobObj.id)}/`);
        cadHeatmapDataCache = null;
        if (out.job) {
          renderCadJobDetail(out.job);
          syncCadScaleControls(out.job);
        }
        if (currentSession) {
          await refreshProject();
          syncCadViewportFromSession(currentSession, true);
        }
        const pct = Math.round((Number(out.output_scale) || 1) * 100);
        const d = out.dimensions_mm;
        showToast(
          `CAD Scaled to ${pct}%`,
          d ? `New size: ${d.x} × ${d.y} × ${d.z} mm · QA & comparison updated.` : "QA & comparison updated.",
          "ok"
        );
      });
    }

    document.getElementById("btnCadApplyScale")?.addEventListener("click", (e) => {
      if (!activeCadJobObj?.id) return;
      const tMm = Number(document.getElementById("cadInstantScaleTargetMm")?.value || "");
      const pct = Number(document.getElementById("cadInstantScalePct")?.value || 100);
      const body = Number.isFinite(tMm) && tMm > 0
        ? { target_axis: "longest", target_mm: tMm }
        : { scale_percent: pct };
      _applyCadScaleRequest(
        `/api/cad-agent/jobs/${encodeURIComponent(activeCadJobObj.id)}/scale`,
        body,
        e.currentTarget,
        "Scaling…"
      );
    });
    document.getElementById("btnCadUndoScale")?.addEventListener("click", (e) => {
      if (!activeCadJobObj?.id) return;
      _applyCadScaleRequest(
        `/api/cad-agent/jobs/${encodeURIComponent(activeCadJobObj.id)}/scale/undo`,
        {},
        e.currentTarget,
        "Resetting…"
      );
    });

    // §3 Opt-In Automatic Fallback Allowlist UI
    let fallbackAllowlistDraft = [];
    function renderAutoFallbackAllowlist(statusData) {
      const box = document.getElementById("cadFallbackAllowlistBox");
      const chk = document.getElementById("chkAllowAutoFallback");
      const maxInp = document.getElementById("cadFallbackMaxUsd");
      if (!box || !chk) return;
      const norm = normalizeAutoFallbackConfig(statusData?.config);
      chk.checked = norm.allow_auto_fallback;
      if (maxInp) maxInp.value = String(norm.auto_fallback_max_usd);
      box.classList.toggle("disabled", !chk.checked);

      const candidates = filterConfiguredFallbackCandidates(statusData?.providers || [], statusData?.config || {});
      const enabledKeys = new Set(norm.auto_fallback_allowlist.map((x) => `${x.provider}::${x.model}`));
      fallbackAllowlistDraft = candidates.map((c) => ({
        ...c,
        enabled: enabledKeys.has(`${c.provider}::${c.model}`),
      }));

      const paintRows = () => {
        if (!fallbackAllowlistDraft.length) {
          const empty = document.createElement("div");
          empty.style.cssText = "font-size:11.5px;color:var(--muted);";
          empty.textContent = "No additional configured providers available for fallback.";
          box.replaceChildren(empty);
          return;
        }
        const rows = fallbackAllowlistDraft.map((item, idx) => {
          const row = document.createElement("div");
          row.className = "fallback-row";
          const lbl = document.createElement("label");
          lbl.style.cssText = "display:flex;align-items:center;gap:8px;font-size:12px;cursor:pointer;";
          const cb = document.createElement("input");
          cb.type = "checkbox";
          cb.checked = Boolean(item.enabled);
          cb.addEventListener("change", () => {
            fallbackAllowlistDraft[idx].enabled = cb.checked;
          });
          const span = document.createElement("span");
          span.textContent = item.model ? `${item.name} (${item.model})` : item.name;
          lbl.append(cb, span);

          const btns = document.createElement("div");
          btns.className = "row-auto";
          btns.style.gap = "4px";
          const upBtn = document.createElement("button");
          upBtn.type = "button";
          upBtn.className = "sm ghost";
          upBtn.setAttribute("aria-label", "Move up");
          upBtn.textContent = "↑";
          upBtn.disabled = idx === 0;
          upBtn.addEventListener("click", () => {
            fallbackAllowlistDraft = reorderFallbackAllowlist(fallbackAllowlistDraft, idx, -1);
            paintRows();
          });
          const downBtn = document.createElement("button");
          downBtn.type = "button";
          downBtn.className = "sm ghost";
          downBtn.setAttribute("aria-label", "Move down");
          downBtn.textContent = "↓";
          downBtn.disabled = idx === fallbackAllowlistDraft.length - 1;
          downBtn.addEventListener("click", () => {
            fallbackAllowlistDraft = reorderFallbackAllowlist(fallbackAllowlistDraft, idx, 1);
            paintRows();
          });
          btns.append(upBtn, downBtn);
          row.append(lbl, btns);
          return row;
        });
        box.replaceChildren(...rows);
      };
      paintRows();
    }

    document.getElementById("chkAllowAutoFallback")?.addEventListener("change", (e) => {
      document.getElementById("cadFallbackAllowlistBox")?.classList.toggle("disabled", !e.target.checked);
    });
    document.getElementById("btnSaveAutoFallback")?.addEventListener("click", async () => {
      const enabled = Boolean(document.getElementById("chkAllowAutoFallback")?.checked);
      const maxUsd = Number(document.getElementById("cadFallbackMaxUsd")?.value) || 1.0;
      const allowlist = fallbackAllowlistDraft
        .filter((x) => x.enabled)
        .map((x) => ({ provider: x.provider, model: x.model }));
      try {
        const res = await fetch("/api/cad-agent/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            allow_auto_fallback: enabled,
            auto_fallback_allowlist: allowlist,
            auto_fallback_max_usd: maxUsd,
          }),
        });
        if (res.ok) {
          showToast("Auto-fallback saved", enabled ? "Opt-in fallback enabled for selected providers." : "Automatic fallback is OFF.", "ok");
          fetchCadAgentStatus(false);
        } else {
          const err = await res.json().catch(() => ({}));
          showToast("Auto-fallback not saved", err.detail || `HTTP ${res.status}`, "warn");
        }
      } catch (err) {
        showToast("Auto-fallback error", String(err?.message || err), "error");
      }
    });

    // §5 Bench Commissioning Wizard Modal
    const benchWizard = createBenchWizardController({
      modalEl: document.getElementById("benchWizardModal"),
      openModalFn: openModal,
      closeModalFn: closeModal,
      fetcher: (...args) => fetch(...args),
      toastFn: showToast,
      onRigSnapshot: (snap) => {
        if (typeof renderRigState === "function" && snap) renderRigState(snap, null);
      },
    });
    document.querySelectorAll("[data-open-bench-wizard]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const activeProfile = lastRigSnapshot?.rig_profile || "motorized_rig";
        benchWizard.open(activeProfile);
      });
    });

    // Wave 1 AutoRig Kinematic Calibration Wizard Modal
    let wizardStartedLiveView = false;
    const rigCalWizard = createRigCalWizardController({
      modalEl: document.getElementById("rigCalWizardModal"),
      openModalFn: openModal,
      closeModalFn: closeModal,
      fetchFn: (...args) => fetch(...args),
      showToast,
      getLiveState: () => ({
        streaming: liveViewOn && Date.now() - lastLiveFrameAtMs < 3000,
        phoneConnected: lastPhoneConnected,
        liveViewSupported: phoneSupportsLiveView,
        torchAvailable: remoteTorchAvailable,
        torchOn: remoteTorchOn,
        focusSupported: remoteFocusSupported,
        focusBusy: remoteFocusBusy,
        focusLocked: remoteFocusLocked,
      }),
      onTorch: () => document.getElementById("btnRemoteTorch").click(),
      onFocusPlatter: () => requestPlatterFocus(),
      onConnectPhone: () => {
        rigCalWizard.close();
        studioShellRef?.setRigDrawerOpen(true, "hardware");
      },
      onOpen: () => {
        // Borrow the live view for the wizard, and hand it back the way it was
        if (liveViewOn || !phoneSupportsLiveView || studioWs?.readyState !== WebSocket.OPEN) return;
        wizardStartedLiveView = true;
        studioWs.send(JSON.stringify({ type: "set_live_view", enabled: true }));
      },
      onClose: () => {
        if (!wizardStartedLiveView) return;
        wizardStartedLiveView = false;
        if (studioWs?.readyState === WebSocket.OPEN && !studioShellRef?.view.isPipOpen()) {
          studioWs.send(JSON.stringify({ type: "set_live_view", enabled: false }));
        }
      },
      onSaved: (cal) => {
        if (cal) {
          lastRigCalibration = cal;
          updateRigCalibrationPill();
        }
      },
    });
    rigCalWizardRef = rigCalWizard;
    document.getElementById("btnOpenRigCalWizard")?.addEventListener("click", () => {
      rigCalWizard.open(getCurrentRigCalContext());
    });

    const rigVibration = createRigVibrationController({
      modalEl: document.getElementById("rigVibrationModal"),
      pillBtnEl: document.getElementById("btnOpenRigVibModal"),
      openModalFn: openModal,
      closeModalFn: closeModal,
      fetchFn: (...args) => fetch(...args),
      showToast,
      getRigStatus: () => lastRigSnapshot,
      onUpdated: (_profile, rigStatus) => {
        if (rigStatus && typeof rigStatus === "object") {
          lastRigSnapshot = rigStatus;
          renderRigState(rigStatus, null);
        }
      },
    });
    rigVibrationRef = rigVibration;
    document.getElementById("btnOpenRigVibModal")?.addEventListener("click", () => {
      rigVibration.open();
    });

    // §6 In-App Build & Wiring Guides Hub Modal
    const guidesHub = createGuidesHubController({
      modalEl: document.getElementById("guidesModal"),
      openModalFn: openModal,
      closeModalFn: closeModal,
      openLightboxFn: (url, title) => openLightbox(url, title),
      openBenchWizardFn: () => benchWizard.open(lastRigSnapshot?.rig_profile || "motorized_rig"),
      fetcher: (...args) => fetch(...args),
      toastFn: showToast,
      copyFn: copyTextToClipboard,
    });
    document.getElementById("btnOpenGuides")?.addEventListener("click", () => guidesHub.open());
    document.querySelectorAll("[data-guide-open]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const category = btn.dataset.guideOpen || "wiring";
        const isXl = String(lastRigSnapshot?.rig_profile || "").includes("xl");
        let guideId = btn.dataset.guideId || "";
        if (btn.dataset.guideProfile === "active") {
          guideId = isXl ? "bom-xl-motorized" : "bom-compact-motorized";
        } else if (btn.dataset.guideAnimation === "active") {
          guideId = isXl ? "viewer-autorig-xl" : "viewer-autorig-compact";
        }
        guidesHub.open({ category, guideId: guideId || undefined });
      });
    });

    // Pre-Flight Run Brief & Studio Defaults Modal
    const preflightModal = createPreflightModalController({
      modalEl: document.getElementById("preflightModal"),
      doc: document,
      openModalFn: openModal,
      closeModalFn: closeModal,
      getState: () => buildAutopilotReadinessContext(currentSession),
      getModelChoices: (provId) => modelChoicesFor(provId),
      getDefaultModelForProvider: (provId) => defaultModelFor(provId),
      fetchProviderModelsFn: (provId) => fetchProviderModels(provId),
      providerNeedsKeyFn: (provId, typedKey) => providerNeedsKey(provId, typedKey),
      onSaveAiConfig: async ({ ai_provider, model }) => {
        const body = { ai_provider: String(ai_provider || "").trim() };
        if (typeof model === "string" && model.trim()) body.model = model.trim();
        const res = await fetch("/api/cad-agent/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (handleCadAgentForbidden(res)) return;
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("AI model not saved", err.detail || res.statusText, "error");
          return;
        }
        const provEl = document.getElementById("cadAiProvider");
        if (provEl && body.ai_provider) provEl.value = body.ai_provider;
        const modelEl = document.getElementById("cadAiModel");
        if (modelEl && body.model !== undefined) modelEl.value = body.model;
        await fetchCadAgentStatus(false);
      },
      onSaveDefaults: async (patch) => {
        const ok = await saveWorkflowPreferences(patch);
        if (ok) showToast("Studio defaults updated", "Saved for future scans and CAD runs.", "ok");
      },
      onPersistProject: async (brief) => {
        applyBriefToTab2Form(brief);
        const ctxPayload = {
          rebuild_goal: brief.goal || "exact_replica",
          feature_flags: Array.isArray(brief.featureFlags) ? brief.featureFlags : [],
          critical_measurements: (() => {
            const c = typeof collectCadContext === "function" ? collectCadContext() : { ok: true };
            return c.ok && Array.isArray(c.cadContext?.critical_measurements)
              ? c.cadContext.critical_measurements
              : [];
          })(),
          part_function: String(brief.purpose || "").trim().slice(0, 400),
        };
        await persistAutopilotSettings({
          name: brief.projectName,
          mat_preset: brief.matPreset,
          material: brief.material,
          support_material: brief.supportMaterial,
          checkpoints: brief.checkpoints,
          skip_auto_pipelines: Boolean(brief.skipAutoPipelines),
          pipeline_overrides: normalizePipelineOverrides(brief.pipelineOverrides, Boolean(brief.skipAutoPipelines)),
          cad_goal: brief.goal,
          cad_include_scan_photos: brief.includeScanPhotos,
          cad_scan_photo_count: brief.scanPhotoCount,
          cad_require_review: brief.requireReview,
          cad_context: ctxPayload,
          cad_ai_provider: String(brief.aiProvider || "").trim(),
          cad_model: String(brief.model || "").trim(),
          surface_mode: brief.surfaceMode,
          capture_profile: brief.captureProfile,
          preflight_confirmed_at: brief.confirmPreflight ? (brief.preflight_confirmed_at || new Date().toISOString()) : undefined,
        });
      },
      onCreateProject: async (brief) => {
        const autoPipeline = {
          enabled: Boolean(brief.autopilotEnabled),
          auto_cad: Boolean(brief.autopilotAutoCad),
          ai_nbv_infill: Boolean(brief.autopilotNbvInfill),
          ai_prescan_setup: Boolean(brief.aiPrescanSetup),
          material: brief.material,
          multi_material: { support: brief.supportMaterial },
          checkpoints: normalizeCheckpoints(brief.checkpoints),
          skip_auto_pipelines: Boolean(brief.skipAutoPipelines),
          pipeline_overrides: normalizePipelineOverrides(brief.pipelineOverrides, Boolean(brief.skipAutoPipelines)),
          cad_goal: brief.goal,
          cad_include_scan_photos: Boolean(brief.includeScanPhotos),
          cad_scan_photo_count: brief.scanPhotoCount,
          cad_require_review: Boolean(brief.requireReview),
          cad_ai_provider: String(brief.aiProvider || "").trim(),
          cad_model: String(brief.model || "").trim(),
          cad_context: {
            rebuild_goal: brief.goal || "exact_replica",
            feature_flags: Array.isArray(brief.featureFlags) ? brief.featureFlags : [],
            critical_measurements: [],
            part_function: String(brief.purpose || "").trim().slice(0, 400),
          },
          preflight_confirmed_at: brief.preflight_confirmed_at || new Date().toISOString(),
        };
        const ok = await createProject(brief.projectName, brief.matPreset, {
          surface_mode: brief.surfaceMode,
          capture_profile: brief.captureProfile,
          notes: String(brief.notes || "").trim(),
          auto_pipeline: autoPipeline,
        });
        if (!ok) return false;
        switchTab("scan");
        return true;
      },
      onLaunchScan: async () => {
        await startMotorizedAutoScan(false);
      },
      onArmRig: async (btnEl) => {
        if (!activeVisionStatus?.control_enabled && !cadAgentStatus?.ai_rig_control_enabled) {
          const enabled = await toggleAiRigControlConsent(btnEl);
          if (!enabled) return;
        }
        await toggleActiveVisionArm(btnEl);
      },
      onOpenSettings: () => {
        switchTab("cad-agent");
        const dr = document.getElementById("cadConnectorsDrawer");
        if (dr) {
          dr.dataset.userToggled = "1";
          dr.open = true;
          dr.scrollIntoView?.({ behavior: "smooth", block: "start" });
        }
      },
      onPrinterChange: (printerId) => {
        activePrinterId = printerId;
        syncPrinterUI();
        checkPrinterFitForActivePart();
        onCadBriefFormChanged();
      },
    });
    preflightModalRef = preflightModal;

    document.getElementById("btnAutopilotEditBrief")?.addEventListener("click", (e) => {
      preflightModal.open({ mode: "edit_brief", triggerEl: e.currentTarget });
    });
    document.getElementById("btnOpenStudioDefaults")?.addEventListener("click", (e) => {
      preflightModal.open({ mode: "studio_defaults", triggerEl: e.currentTarget });
    });
    document.getElementById("btnSaveCadAsDefault")?.addEventListener("click", (e) =>
      withButtonBusy(e.currentTarget, "Saving…", async () => {
        const snap = getCurrentBriefSnapshot();
        const ok = await saveWorkflowPreferences({
          default_material: snap.material,
          default_support_material: snap.supportMaterial,
          default_checkpoints: normalizeCheckpoints(snap.checkpoints),
          default_cad_goal: snap.goal,
          default_cad_feature_flags: snap.featureFlags,
          default_cad_include_scan_photos: snap.includeScanPhotos,
          default_cad_scan_photo_count: snap.scanPhotoCount,
          require_independent_review: snap.requireReview,
          default_surface_mode: snap.surfaceMode,
          default_capture_profile: snap.captureProfile,
        });
        if (ok) showToast("Studio defaults updated", "Saved your current CAD & scan settings as Studio Defaults.", "ok");
      })
    );

    // Keyboard shortcuts: M / S (Measure & Scale on Scan tab), H (Heatmap on CAD tab), Escape (close caliper popover / clear measure)
    document.addEventListener("keydown", (e) => {
      if (anyModalOpen() || e.metaKey || e.ctrlKey || e.altKey) return;
      const tag = String(e.target?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select" || e.target?.isContentEditable) return;
      if (e.key === "Escape") {
        const pop = document.getElementById("caliperScalePopover");
        if (pop && !pop.hidden) {
          closeCaliperScalePopover();
          return;
        }
        if (scanViewport.isMeasuring()) {
          scanViewport.stopMeasuring();
        }
        return;
      }
      if (studioShellRef?.isAnyDrawerOpen?.()) return;
      if (document.activeElement?.closest?.("#agentChatPanel, #studioProjectsDrawer, #studioRigDrawer")) return;
      const k = e.key.toLowerCase();
      if (k === "m" || k === "s") {
        if (activeTab === "scan") {
          e.preventDefault();
          if (!scanViewport.isMeasuring()) scanViewport.startMeasuring();
        }
      } else if (k === "h" && activeTab === "cad-agent") {
        const btn = document.getElementById("btnCadHeatmapToggle");
        if (btn && !btn.disabled) {
          e.preventDefault();
          toggleCadHeatmap();
        }
      }
    });

    // =========================================================================
    // Unified 4-Stage Agentic Studio Shell + 3D Surface Pins + Dedicated Agent Chat
    // =========================================================================
    async function submitSurfacePinsRevision(extraNotes = "", btnEl = null) {
      const payload = pinManagerRef ? pinManagerRef.buildRevisionPayload(extraNotes) : { instructions: extraNotes, pins: [] };
      const instructions = String(payload.instructions || "").trim();
      if (!instructions) {
        showToast("Add a pin or note first", "Drop a 3D pin on the part or type a change instruction.", "warn");
        return false;
      }
      const targetJob = activeCadJobObj || lastDisplayedCadJob;
      if (!targetJob?.id) {
        setProjectNotes([projectNotesValue().trim(), instructions].filter(Boolean).join("\n\n"));
        persistAutopilotSettings();
        studioShellRef?.setStage?.(2);
        showToast("Pin notes added to the run brief", "Click ✨ AI Mesh → CAD to build with your pinned callouts.", "ok");
        return true;
      }
      const run = async () => {
        const res = await projectFetch(`/api/cad-agent/jobs/${encodeURIComponent(targetJob.id)}/request-changes`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            instructions,
            pins: payload.pins,
          }),
        });
        if (handleCadAgentForbidden(res)) return false;
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Revision request failed", err.detail || res.statusText, "error");
          return false;
        }
        const out = await res.json().catch(() => ({}));
        pinManagerRef?.clearAllPins({ silent: true });
        if (out.job) renderCadJobDetail(out.job);
        await fetchCadAgentStatus();
        await selectCadAgentJob(targetJob.id);
        showToast(
          `Revision submitted${out.revision ? ` (Rev #${out.revision})` : ""}`,
          `Sent ${payload.pins.length || 1} change callout(s) to the CAD agent.`,
          "ok"
        );
        return true;
      };
      return btnEl ? withButtonBusy(btnEl, "Sending…", run) : run();
    }

    async function continueStoppedScanFlow(kind, btnEl = null) {
      if (!currentSession?.id) return false;
      const run = async () => {
        if (kind === "recon_cancelled") {
          document.getElementById("btnReconstruct")?.click();
          return true;
        }
        const res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/auto-scan/resume`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ auto_connect_rig: true }),
        });
        if (res.ok) {
          const st = await res.json().catch(() => null);
          if (st) renderRigState(null, st);
          showToast("Scan resumed ✓", "Continuing from stopped angle with existing photos preserved.", "ok");
          return true;
        }
        if (res.status === 404 || res.status === 400) {
          await startMotorizedAutoScan(false);
          return true;
        }
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        showToast("Could not resume scan", err.detail || res.statusText, "error");
        return false;
      };
      return btnEl ? withButtonBusy(btnEl, "Resuming…", run) : run();
    }

    async function discardStoppedScanFlow(btnEl = null) {
      if (!currentSession?.id) return false;
      const run = async () => {
        let res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/auto-scan/discard`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        if (res.status === 404) {
          res = await projectFetch(`/api/sessions/${encodeURIComponent(currentSession.id)}/frames`, {
            method: "DELETE",
          });
        }
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          showToast("Could not discard scan", err.detail || res.statusText, "error");
          return false;
        }
        const out = await res.json().catch(() => ({}));
        lastAutoScanState = out.auto_scan || { status: "idle", can_resume: false };
        resetReconMonitor();
        if (Number(currentSession?.active_scan_pass || 1) !== 2 || !scanModel(currentSession)) {
          clearStudioMesh();
          cadViewport.clearScanGhost?.();
        } else {
          liveMeshGeneration += 1;
          lastLiveMeshSeq = 0;
          scanViewport.clearLiveMesh();
          scanViewport.clearCameraFrustums();
        }
        await refreshProject();
        syncStudioShellState();
        showToast("Current scan discarded", "Captured frames cleared and scan state reset.", "ok");
        return true;
      };
      return btnEl ? withButtonBusy(btnEl, "Discarding…", run) : run();
    }

    pinManagerRef = createPinManager({
      stageEl: document.getElementById("studioStageViewportSlot"),
      overlayEl: document.getElementById("studioPinLayer"),
      popoverEl: document.getElementById("studioPinPopover"),
      getActiveViewport: () => studioShellRef?.getActiveViewport?.() || cadViewport,
      getActiveLayer: () => studioShellRef?.getStageLayer?.() || "cad",
      onChange: () => {
        studioShellRef?.syncPinsUi?.();
      },
      onSendPinToAgent: () => {
        agentChatRef?.focusComposer?.();
      },
      showToastFn: showToast,
    });

    agentChatRef = createAgentChatPanel({
      panelEl: document.getElementById("agentChatPanel"),
      toggleBtnEl: document.getElementById("btnToggleAgentChat"),
      liveDotEl: document.getElementById("agentChatLiveDot"),
      unreadBadgeEl: document.getElementById("agentChatUnreadBadge"),
      pinManager: pinManagerRef,
      getContext: () => ({
        cadJob: activeCadJobObj || lastDisplayedCadJob,
        prescanSetup: currentSession?.prescan_setup || null,
        pipelineRun: lastPipelineRunObj,
        activeStage: studioShellRef?.getStage?.() || 1,
        hasScanMesh: Boolean(currentSession?.metrology || scanViewport?.hasMesh?.()),
        meshEditOpen,
        projectName: currentSession?.name || "",
        modelLabel: formatModelLabel(document.getElementById("cadAiModel")?.value || cadAgentStatus?.config?.model || ""),
      }),
      onOpenArtifact: (art) => {
        if (!art?.url) return;
        openFilePreviewModal({ url: art.url, name: art.name || art.label || "artifact" });
      },
      onTargetChange: (nextTarget) => {
        const nextKind = String(nextTarget?.kind || "");
        const hasScan = Boolean(currentSession?.metrology || scanViewport?.hasMesh?.());
        if (nextKind === "mesh_edit" && hasScan && !meshEditOpen) {
          meshEditOpen = true;
          syncStudioShellState();
        } else if (nextKind && nextKind !== "mesh_edit" && meshEditOpen) {
          meshEditOpen = false;
          syncStudioShellState();
        }
      },
      onActGate: async ({ gateId, actionId, note, gate } = {}) => {
        if (!currentSession?.id || !gateId || !actionId) {
          return { ok: false, error: "Missing session, gate, or action" };
        }
        try {
          const res = await projectFetch(
            `/api/sessions/${encodeURIComponent(currentSession.id)}/chat/gates/${encodeURIComponent(gateId)}/act`,
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                action_id: String(actionId),
                note: note ? String(note) : "",
              }),
            }
          );
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            return {
              ok: false,
              error: data?.detail || data?.error || res.statusText || `HTTP ${res.status}`,
            };
          }
          if (Number.isFinite(Number(data.latest_seq))) {
            lastProjectChatSeq = Math.max(lastProjectChatSeq, Number(data.latest_seq));
          }
          if (data.event) {
            agentChatRef?.upsertProjectEvent?.(data.event);
          }
          const maybeGateMeshEdit = data.result?.mesh_edit
            || (data.result && typeof data.result === "object" && ("pending" in data.result || "model_url" in data.result) ? data.result : null);
          if (maybeGateMeshEdit) {
            await handleMeshEditUpdated(maybeGateMeshEdit);
          }
          if (data.result?.prescan_setup && currentSession) {
            currentSession.prescan_setup = data.result.prescan_setup;
            renderPrescanSetupUI(currentSession);
          }
          return {
            ok: true,
            already_resolved: Boolean(data.already_resolved),
            event: data.event || null,
          };
        } catch (err) {
          return { ok: false, error: err?.message || "Network error" };
        }
      },
      onQuickAction: (act) => {
        if (act?.id === "inspect_gate") {
          const target = act.inspect_target || act.inspectTarget || act;
          const stageNum = Number(target?.stage);
          if (Number.isFinite(stageNum) && stageNum >= 1 && stageNum <= 4) {
            studioShellRef?.setStage?.(stageNum);
          }
          const layerName = String(target?.layer || "").toLowerCase();
          if (layerName && ["raw", "heatmap", "cad"].includes(layerName)) {
            studioShellRef?.setStageLayer?.(layerName);
          }
        } else if (act?.id === "pipe_approve") {
          if (act.runId) activePipelineRunId = act.runId;
          resumePipelineWithPayload({ decision: "approve", reply_message: "approve" }, null, "Approving…");
        } else if (act?.id === "pipe_reject") {
          if (act.runId) activePipelineRunId = act.runId;
          resumePipelineWithPayload({ decision: "reject", reply_message: "reject" }, null, "Rejecting…");
        } else if (act?.id === "prescan_part_removed") {
          void sendPrescanCalibrationAck("part_removed");
        } else if (act?.id === "prescan_override_skip") {
          void sendPrescanCalibrationAck("override_skip");
        } else if (act?.id === "prescan_part_replaced") {
          void sendPrescanCalibrationAck("part_replaced");
        } else if (act?.id === "prescan_cancel") {
          void cancelPrescanSetupFlow();
        } else if (act?.id === "start_cad_build") {
          switchTab("cad-agent");
          document.getElementById("btnRunCadAgent")?.click();
        }
      },
      onSendMessage: async ({ text, instructions, pins, target, route, messageId, updateMessage }) => {
        const resolvedTarget = target && typeof target === "object"
          ? { kind: String(target.kind || route?.kind || "cad_brief"), id: target.id ?? route?.jobId ?? route?.runId ?? null }
          : { kind: String(route?.kind || "cad_brief"), id: route?.jobId || route?.runId || null };
        const msgText = instructions || text;

        if (currentSession?.id) {
          let unifiedRes = null;
          try {
            unifiedRes = await projectFetch(
              `/api/sessions/${encodeURIComponent(currentSession.id)}/chat/send`,
              {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  client_message_id: messageId,
                  target: resolvedTarget,
                  text: msgText,
                  pins: Array.isArray(pins) ? pins : [],
                }),
              }
            );
          } catch (netErr) {
            updateMessage?.({
              delivery_state: "failed",
              delivery_tag: "Failed — tap Retry",
              tone: "warn",
            });
            return { ok: false, error: netErr?.message || "Network error" };
          }
          if (unifiedRes && unifiedRes.status !== 404) {
            if (unifiedRes.ok) {
              const out = await unifiedRes.json().catch(() => ({}));
              if (Number.isFinite(Number(out.latest_seq))) {
                lastProjectChatSeq = Math.max(lastProjectChatSeq, Number(out.latest_seq));
              }
              updateMessage?.({
                delivery_state: "delivered",
                delivery_tag: out.delivery_tag || "Delivered",
              });
              if (out.event) {
                agentChatRef?.upsertProjectEvent?.(out.event);
              }
              if (pins?.length && resolvedTarget.kind !== "cad_brief") {
                pinManagerRef?.clearAllPins?.({ silent: true });
              }
              const tr = out.target_result || null;
              if (tr?.job) renderCadJobDetail(tr.job);
              if (tr?.prescan_setup && currentSession) {
                currentSession.prescan_setup = tr.prescan_setup;
                renderPrescanSetupUI(currentSession);
              }
              const maybeSendMeshEdit = tr?.mesh_edit
                || (tr && typeof tr === "object" && ("pending" in tr || "model_url" in tr) ? tr : null);
              if (maybeSendMeshEdit) {
                await handleMeshEditUpdated(maybeSendMeshEdit);
              }
              if (resolvedTarget.kind === "cad_brief" && typeof tr?.notes === "string") {
                setProjectNotes(tr.notes);
              }
              return { ok: true, ...out };
            }
            const err = await unifiedRes.json().catch(() => ({ detail: unifiedRes.statusText }));
            updateMessage?.({
              delivery_state: "failed",
              delivery_tag: "Failed — tap Retry",
              tone: "warn",
            });
            return { ok: false, error: err?.detail || unifiedRes.statusText || `HTTP ${unifiedRes.status}` };
          }
        }

        // Pre-merge 404 fallback to per-feature endpoints (never silently falls back to notes for non-brief targets)
        const routeKind = String(resolvedTarget.kind || route?.kind || "cad_brief");
        const targetId = resolvedTarget.id || route?.jobId || route?.runId || null;
        if (
          (routeKind === "prescan_live_steer" || routeKind === "prescan_queue_steer" || routeKind === "prescan_steer" || routeKind === "prescan")
          && currentSession?.id
        ) {
          try {
            const res = await projectFetch(
              `/api/sessions/${encodeURIComponent(currentSession.id)}/prescan-setup/reply`,
              {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ message: msgText, client_message_id: messageId }),
              }
            );
            if (res.ok) {
              const out = await res.json().catch(() => ({}));
              const fallbackTag = routeKind === "prescan_live_steer"
                ? "Sent to live thread (next turn)"
                : "Queued for agent (next turn)";
              updateMessage?.({ delivery_state: "delivered", delivery_tag: out.delivery_tag || fallbackTag });
              if (currentSession && out.prescan_setup) {
                currentSession.prescan_setup = out.prescan_setup;
                renderPrescanSetupUI(currentSession);
              }
            } else {
              const err = await res.json().catch(() => ({ detail: res.statusText }));
              updateMessage?.({ delivery_state: "failed", delivery_tag: "Failed — tap Retry", tone: "warn" });
              agentChatRef?.addMessage({ role: "assistant", sender: "System", tone: "warn", text: `Pre-scan message failed: ${err.detail || res.statusText}` });
            }
          } catch (_) {
            updateMessage?.({ delivery_state: "failed", delivery_tag: "Failed — tap Retry", tone: "warn" });
          }
          return;
        }
        if (
          (routeKind === "cad_reply" || routeKind === "cad_live_steer" || routeKind === "cad_queue_steer" || routeKind === "cad_job")
          && targetId
        ) {
          try {
            const res = await projectFetch(`/api/cad-agent/jobs/${encodeURIComponent(targetId)}/reply`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ message: msgText, pins, client_message_id: messageId }),
            });
            if (res.ok) {
              const out = await res.json().catch(() => ({}));
              const fallbackTag = routeKind === "cad_reply"
                ? "Reply sent · Resuming"
                : (routeKind === "cad_live_steer" ? "Sent to live thread (next turn)" : "Queued for agent (checked between steps)");
              updateMessage?.({ delivery_state: "delivered", delivery_tag: out.delivery_tag || fallbackTag });
              if (pins?.length) pinManagerRef?.clearAllPins?.({ silent: true });
              if (out.job) renderCadJobDetail(out.job);
            } else {
              const err = await res.json().catch(() => ({ detail: res.statusText }));
              updateMessage?.({ delivery_state: "failed", delivery_tag: "Failed — tap Retry", tone: "warn" });
              agentChatRef?.addMessage({ role: "assistant", sender: "System", tone: "warn", text: `Message failed: ${err.detail || res.statusText}` });
            }
          } catch (_) {
            updateMessage?.({ delivery_state: "failed", delivery_tag: "Failed — tap Retry", tone: "warn" });
          }
          return;
        }
        if (routeKind === "pipeline_gate" && targetId) {
          const inp = document.getElementById("pipeResumeReplyInput");
          if (inp) inp.value = text;
          document.getElementById("btnPipeResumeRun")?.click();
          updateMessage?.({ delivery_state: "delivered", delivery_tag: "Sent to pipeline gate" });
          agentChatRef?.addMessage({ role: "assistant", sender: "Extensions Pipeline", tone: "ok", text: "Sent gate response to paused extension step." });
          return;
        }
        if (routeKind === "cad_revision" && targetId) {
          const ok = await submitSurfacePinsRevision(text);
          if (ok) {
            updateMessage?.({ delivery_state: "delivered", delivery_tag: pins?.length ? `Started revision (${pins.length} pin${pins.length === 1 ? "" : "s"})` : "Started revision" });
            agentChatRef?.addMessage({
              role: "assistant",
              sender: "CAD Agent",
              tone: "ok",
              text: pins.length
                ? `Revision queued with ${pins.length} pinned 3D callout${pins.length === 1 ? "" : "s"}.`
                : "Revision queued — updating CAD solid & renders.",
            });
          } else {
            updateMessage?.({ delivery_state: "failed", delivery_tag: "Failed — tap Retry", tone: "warn" });
          }
          return;
        }
        if (routeKind !== "cad_brief" && routeKind !== "extensions_note") {
          updateMessage?.({ delivery_state: "failed", delivery_tag: "Failed — tap Retry", tone: "warn" });
          return;
        }
        // Only save to Run Brief when target is explicitly cad_brief / extensions_note
        setProjectNotes([projectNotesValue().trim(), msgText].filter(Boolean).join("\n"));
        const saved = await persistAutopilotSettings();
        if (saved === false) {
          updateMessage?.({ delivery_state: "failed", delivery_tag: "Failed — tap Retry", tone: "warn" });
          return;
        }
        updateMessage?.({ delivery_state: "delivered", delivery_tag: "Saved to Run Brief" });
        const hasScanMesh = Boolean(currentSession?.metrology || scanViewport?.hasMesh?.());
        agentChatRef?.addMessage({
          role: "assistant",
          sender: "CAD Agent",
          text: routeKind === "extensions_note"
            ? "Context noted. Select an extension or pipeline in Stage 4 to run, or open a paused gate to approve/reject."
            : "Added to your run brief. Open AI → CAD and click ✨ AI Mesh → CAD when ready.",
          actions: (routeKind !== "extensions_note" && hasScanMesh)
            ? [{ id: "start_cad_build", label: "✨ Start CAD Build", cls: "primary" }]
            : [],
        });
      },
    });

    studioShellRef = createStudioShell({
      doc: document,
      win: window,
      pinManager: pinManagerRef,
      agentChat: agentChatRef,
      scanViewport,
      cadViewport,
      callbacks: {
        switchTab: (tab, opts) => switchTab(tab, opts),
        showToast,
        syncLayerCameraAngle: ({ fromLayer, toLayer }) => {
          pendingAlignmentCameraSync = null;
          const fromVp = fromLayer === "raw" ? scanViewport : cadViewport;
          const toVp = toLayer === "raw" ? scanViewport : cadViewport;
          const viewState = fromVp?.getViewSyncState?.();
          if (viewState?.dirStl) {
            const cad = currentSession ? currentCadModel(currentSession) : null;
            const scan = currentSession ? scanModel(currentSession) : null;
            const scanFileName = scanBasename(scan);
            if (cad && scan && (cad.needsViewAlignmentFetch || !cad.scanToCadColMajor)) {
              ensureCadViewAlignment(currentSession, cad, scan.key || scan.url || "", scanFileName);
              pendingAlignmentCameraSync = {
                sessionId: currentSession.id,
                cadKey: cad.key,
                fromLayer,
                toLayer,
                viewState,
              };
            }
            const dir = fromLayer === "raw" ? "scan_to_cad" : "cad_to_scan";
            const nextPose = transformViewSyncStateBetweenSpaces(
              viewState,
              cad?.scanToCadColMajor || null,
              { direction: dir, alignedPair: Boolean(cad?.alignedPair) }
            );
            if (nextPose) {
              toVp?.syncViewPoseState?.(nextPose);
            }
          }
          if (toLayer === "cad" && currentSession && !cadViewport.hasMesh()) {
            syncCadViewportFromSession(currentSession, true);
          }
        },
        setLiveViewEnabled: (enabled) => {
          if (Boolean(enabled) !== Boolean(liveViewOn)) {
            sendStudioCommand({ type: "set_live_view", enabled: Boolean(enabled) }, "Live View");
          }
        },
        sendRemoteZoom: (zoom) => {
          if (!sendStudioCommand({ type: "set_zoom", zoom }, "Zoom")) return false;
          remoteZoomSource = "manual";
          if (!remoteZoomReported) {
            remoteZoomFactor = zoom;
            renderRemoteCamera();
          }
          syncStudioShellState();
          return true;
        },
        emergencyStopRig: () => {
          if (isAiRigHardwareActive()) {
            document.getElementById("btnAiRigEstop")?.click();
          } else if (autoScanRunning || lastAutoScanStatus === "waiting_for_arm") {
            stopMotorizedAutoScan();
          } else {
            void (async () => {
              try {
                const res = await fetch("/api/rig/jog", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ stop: true }),
                });
                if (!res.ok) {
                  const err = await res.json().catch(() => ({ detail: res.statusText }));
                  showRigStopFailedAlert(err.detail || res.statusText);
                  return;
                }
                const data = await res.json().catch(() => null);
                if (data) renderRigState(data, null);
                showToast("Stop Rig Sent", "Motorized rig motion halted.", "warn", 4000);
              } catch (err) {
                showRigStopFailedAlert(err?.message || "Network error sending stop command");
              }
            })();
          }
        },
        toggleMeshEdit: () => {
          const hasScan = Boolean(currentSession?.metrology || scanViewport?.hasMesh?.());
          if (!hasScan) {
            meshEditOpen = false;
            syncStudioShellState();
            return false;
          }
          meshEditOpen = !meshEditOpen;
          syncStudioShellState();
          if (meshEditOpen) {
            agentChatRef?.setTarget?.({ kind: "mesh_edit", id: null });
            agentChatRef?.setOpen?.(true, { focusInput: true });
            agentChatRef?.syncRouteUi?.();
          } else {
            if (agentChatRef?.getActiveTarget?.()?.kind === "mesh_edit") {
              agentChatRef?.setTarget?.(null);
            }
            agentChatRef?.syncRouteUi?.();
          }
          return meshEditOpen;
        },
        updateShotBudget: async (maxShots, btnEl) => {
          await updateActiveVisionBudget({ maxShots }, btnEl);
        },
        toggleArmAiRig: async (btnEl) => {
          if (!activeVisionStatus?.control_enabled && !cadAgentStatus?.ai_rig_control_enabled) {
            const enabled = await toggleAiRigControlConsent(btnEl);
            if (!enabled) return;
          }
          await toggleActiveVisionArm(btnEl);
        },
        continueStoppedScan: (kind, btnEl) => continueStoppedScanFlow(kind, btnEl),
        discardStoppedScan: (btnEl) => discardStoppedScanFlow(btnEl),
        submitPinsRevision: (btnEl) => submitSurfacePinsRevision("", btnEl),
        getSelectedCadAdapter: () => selectedCadAdapter,
        selectCadAdapter: (adapterId) => {
          selectedCadAdapter = adapterId;
          cadConnectorFormDirty = true;
          renderCadAdapters();
          syncStudioShellState();
        },
        selectExtension: (extId) => selectExtension(extId, true),
        refreshProjects: () => fetchProjects(),
        openProject: (id) => openProject(id),
        renameProjectInline: async (id, nextName) => {
          const ok = await projectRequest(`/api/sessions/${encodeURIComponent(id)}/settings`, { name: nextName });
          if (ok) {
            await fetchProjects();
            if (currentSession?.id === id) await refreshProject();
            showToast("Project renamed", nextName, "ok");
          }
        },
        deleteProject: (p) => deleteProjects([p], `Delete "${p.name}" with all its photos, 3D models and CAD files? This cannot be undone.`),
        saveCurrentAsDefaults: () => document.getElementById("btnSaveCadAsDefault")?.click(),
        createUntitledProject: async () => {
          const matPreset = studioDefaults?.default_mat_preset || "standard";
          return createProject(UNTITLED_PROJECT_NAME, matPreset, {});
        },
        createProjectFromStage1: async (v) => {
          if (!v.fresh && currentSession?.id) {
            const ok = await persistAutopilotSettings({
              name: v.name,
              mat_preset: v.matPreset,
              surface_mode: v.surfaceMode,
              notes: v.notes,
              enabled: v.autopilot.enabled,
              ai_prescan_setup: Boolean(v.aiPrescanSetup),
              ai_nbv_infill: v.autopilot.infill,
              clean_mesh: v.autopilot.clean,
              auto_cad: v.autopilot.cad,
              material: v.filament,
              filament_slot: v.filamentSlot || "",
              support_material: v.supportMaterial,
              checkpoints: normalizeCheckpoints(v.checkpoints),
              skip_auto_pipelines: Boolean(v.skipAutoPipelines),
              pipeline_overrides: normalizePipelineOverrides(v.pipelineOverrides, Boolean(v.skipAutoPipelines)),
              cad_goal: v.goal,
              scan_recipe: v.scanRecipe,
              cad_ai_provider: document.getElementById("cadAiProvider")?.value?.trim() || currentSession.auto_pipeline?.cad_ai_provider || "",
              cad_model: document.getElementById("cadAiModel")?.value?.trim() || currentSession.auto_pipeline?.cad_model || "",
              ...(v.manualShots ? { manual_shots_per_ring: Number(v.manualShots) } : {}),
            });
            if (ok && v.dualPass) selectScanPreset("dual_flip");
            return ok;
          }
          const ok = await createProject(v.name, v.matPreset, {
            surface_mode: v.surfaceMode,
            notes: v.notes,
            auto_pipeline: {
              enabled: v.autopilot.enabled,
              ai_prescan_setup: Boolean(v.aiPrescanSetup),
              ai_nbv_infill: v.autopilot.infill,
              clean_mesh: v.autopilot.clean,
              auto_cad: v.autopilot.cad,
              material: v.filament,
              filament_slot: v.filamentSlot || "",
              multi_material: { support: v.supportMaterial },
              checkpoints: normalizeCheckpoints(v.checkpoints),
              skip_auto_pipelines: Boolean(v.skipAutoPipelines),
              pipeline_overrides: normalizePipelineOverrides(v.pipelineOverrides, Boolean(v.skipAutoPipelines)),
              cad_goal: v.goal,
              scan_recipe: v.scanRecipe,
              cad_ai_provider: document.getElementById("cadAiProvider")?.value?.trim() || "",
              cad_model: document.getElementById("cadAiModel")?.value?.trim() || "",
              ...(v.manualShots ? { manual_shots_per_ring: Number(v.manualShots) } : {}),
            },
          });
          if (ok && v.dualPass) selectScanPreset("dual_flip");
          return ok;
        },
        aimRigToCurrentView: ({ layer, btnEl }) => aimRigToCurrentView({ layer, btnEl }),
        syncPrinterFilaments: (btnEl) => syncBambuPrinterFilamentsFromExt(btnEl),
        onStage2AiChanged: () => { void persistStage2AiSelection({ saveGlobal: true }); },
        restartCadJob: (btnEl) => { void restartCadJobWithCurrentSettings(activeCadJobObj, btnEl); },
        saveProjectSetup: (patch) => persistAutopilotSettings(patch),
        isManualArm: () => isManualArmMode(),
        isDualPass: () => activeScanPresetId === "dual_flip",
        setDualPass: (on) => selectScanPreset(on ? "dual_flip" : "cad_precision"),
        getGoal: () => cadContextGoal,
        getProjectNotes: () => projectNotesValue(),
        setProjectNotes: (text) => setProjectNotes(text),
        notesAreProjectNotes: () => cadNotesHoldProject,
        getBriefSummary: () => [...runBriefSettings(), projectNotesValue().trim().replace(/\s+/g, " ") || "No notes for the agent"].join(" · "),
        hasScanMesh: () => Boolean(currentSession && scanModel(currentSession)),
        canBlendScan: () => Boolean(currentSession && scanBlendPlan(50).enabled),
        setScanBlend: (pct) => applyScanBlend(pct),
        openArtifact: (art) => openLightbox(art.url, art.label),
        anyModalOpen: () => anyModalOpen(),
      },
    });
    studioShellRef.init();
    printerConnectRef = createPrinterConnectController({
      drawerHostEl: document.getElementById("rigDrawerPrinterConnHost"),
      stage3HostEl: document.getElementById("s4PrinterDispatchHost"),
      stage1ArmHostEl: document.getElementById("s1AutoPrintArmHost"),
      apiFetch: (url, opts) => fetch(url, opts),
      showToastFn: showToast,
      getCurrentSessionId: () => currentSession?.id || "",
      getActivePrinterProfileId: () => activePrinterId || defaultPrinterId || "bambu_h2d_h2c",
      getCurrentSessionFilamentSlot: () => currentSession?.auto_pipeline?.filament_slot || "",
      getCurrentSessionMaterial: () => currentSession?.auto_pipeline?.material || document.getElementById("cadMaterial")?.value || "PETG",
      onOpenPrintersDrawer: () => studioShellRef?.setRigDrawerOpen?.(true, "printers"),
      onChangePartFilament: () => studioShellRef?.openPartFilamentPicker?.(),
      onConnectionsChanged: () => syncStudioShellState(),
      onFilamentsSynced: () => { syncStudioShellState(); fetchExtensions(); },
      onCheckpointBlocked: (res, errBody) => handleCheckpointBlockedResponse(res, errBody),
    });
    // Expose safe non-PII diagnostic handle for browser verification tests
    window.__orbitscanStudio = {
      shell: studioShellRef,
      pins: pinManagerRef,
      chat: agentChatRef,
      scanViewport,
      cadViewport,
      rigCalWizard: rigCalWizardRef,
      printerConnect: printerConnectRef,
      syncState: (patch) => {
        if (patch && typeof patch === "object") {
          if (Object.prototype.hasOwnProperty.call(patch, "autoScan")) {
            lastAutoScanState = patch.autoScan || null;
            lastAutoScanStatus = patch.autoScan?.status || null;
            autoScanRunning = patch.autoScan?.status === "running";
          }
          if (Object.prototype.hasOwnProperty.call(patch, "rig")) {
            lastRigSnapshot = patch.rig || null;
          }
          if (Object.prototype.hasOwnProperty.call(patch, "wsConnected")) {
            studioWsConnected = Boolean(patch.wsConnected);
          }
          if (Object.prototype.hasOwnProperty.call(patch, "hardwareLease")) {
            activeHardwareLease = patch.hardwareLease || null;
          }
          if (Object.prototype.hasOwnProperty.call(patch, "meshEditOpen")) {
            meshEditOpen = Boolean(patch.meshEditOpen);
          }
        }
        return studioShellRef.updateState(patch);
      },
    };

    boot();
