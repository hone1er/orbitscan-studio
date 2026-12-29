// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * AutoRig Kinematic Calibration Wizard (3-Step).
 * Strictly zero-build native ES module using createElement + textContent / replaceChildren.
 */

export const RIG_CAL_STEP_TITLES = [
  "1. Prepare & Center Platter",
  "2. Running Calibration",
  "3. Measured Result & Save",
];

function safeFileSlug(raw) {
  const clean = String(raw || "rig").trim().toLowerCase().replace(/[^a-z0-9_-]+/g, "-");
  return clean.replace(/^-+|-+$/g, "") || "rig";
}

function isoDateString(now) {
  const dt = now instanceof Date && !Number.isNaN(now.getTime()) ? now : new Date();
  return { iso: dt.toISOString(), dateStr: dt.toISOString().slice(0, 10) };
}

function normalizeNonEmpty(value) {
  if (value === null || value === undefined) return "";
  return String(value).trim();
}

function parseFiniteNumber(raw) {
  if (raw === null || raw === undefined) return NaN;
  if (typeof raw === "string" && raw.trim() === "") return NaN;
  const n = Number(raw);
  return Number.isFinite(n) ? n : NaN;
}

function normalizeContext(ctx = {}) {
  const src = ctx && typeof ctx === "object" ? ctx : {};
  return {
    session_id: src.session_id ?? src.sessionId ?? "",
    rig_profile: src.rig_profile ?? src.rigProfile ?? "",
    phone_model: src.phone_model ?? src.phoneModel ?? "",
    lens_zoom: src.lens_zoom ?? src.lensZoom ?? "",
    mat_preset: src.mat_preset ?? src.matPreset ?? "",
  };
}

function classifyPhysicalLensBand(zoomNum) {
  if (zoomNum < 0.95) return "ultra_wide";
  if (zoomNum <= 2.05) return "wide_main";
  return "telephoto";
}

function formatZoomLabel(lensZoom) {
  const raw = normalizeNonEmpty(lensZoom);
  if (!raw) return "";
  return /x$/i.test(raw) ? raw : `${raw}x`;
}

function extractPoseCount(result) {
  if (!result || typeof result !== "object") return null;
  const direct = result.pose_count ?? result.num_poses ?? result.poses_count;
  const n = parseFiniteNumber(direct);
  if (Number.isFinite(n) && n >= 0) return Math.round(n);
  if (Array.isArray(result.poses)) return result.poses.length;
  return null;
}

function extractRmsMm(calibration) {
  if (!calibration || typeof calibration !== "object") return NaN;
  return parseFiniteNumber(calibration.reprojection_rms_mm ?? calibration.rms_mm);
}

function cloneState(s) {
  return {
    ...s,
    context: { ...s.context },
    result: s.result ? { ...s.result } : null,
  };
}

export function classifyRigCalRms(rmsMm) {
  const rms = parseFiniteNumber(rmsMm);
  if (!Number.isFinite(rms) || rms < 0) {
    return { cls: "b-muted", label: "Pending", passed: false, rmsText: "N/A" };
  }
  const rmsText = `±${rms.toFixed(2)} mm`;
  if (rms <= 0.20) {
    return { cls: "b-pass", label: "High Precision", passed: true, rmsText };
  }
  if (rms <= 0.50) {
    return { cls: "b-warn", label: "Acceptable", passed: true, rmsText };
  }
  return { cls: "b-fail", label: "Re-Calibrate Recommended", passed: false, rmsText };
}

export function resolveRigCalBadgeState({
  calibration,
  rigProfile,
  phoneModel,
  lensZoom,
  matPreset,
} = {}) {
  const rms = extractRmsMm(calibration);
  if (!calibration || !Number.isFinite(rms) || rms < 0 || calibration.valid === false) {
    return {
      state: "uncalibrated",
      cls: "b-warn",
      text: "Calibrate Rig (30s)",
      mismatchReasons: [],
    };
  }

  const mismatchReasons = [];

  const checkTextMismatch = (fieldLabel, savedVal, currentVal) => {
    const a = normalizeNonEmpty(savedVal);
    const b = normalizeNonEmpty(currentVal);
    if (!a || !b) return;
    if (a.toLowerCase() !== b.toLowerCase()) {
      mismatchReasons.push(`${fieldLabel} changed (${a} → ${b})`);
    }
  };

  checkTextMismatch("rig_profile", calibration.rig_profile, rigProfile);
  checkTextMismatch("phone_model", calibration.phone_model, phoneModel);
  checkTextMismatch("mat_preset", calibration.mat_preset, matPreset);

  const savedZoomRaw = normalizeNonEmpty(calibration.lens_zoom);
  const currentZoomRaw = normalizeNonEmpty(lensZoom);
  if (savedZoomRaw && currentZoomRaw) {
    const savedZoomNum = parseFiniteNumber(savedZoomRaw);
    const currentZoomNum = parseFiniteNumber(currentZoomRaw);
    if (Number.isFinite(savedZoomNum) && Number.isFinite(currentZoomNum)) {
      const sameWideSensor =
        classifyPhysicalLensBand(savedZoomNum) === "wide_main" &&
        classifyPhysicalLensBand(currentZoomNum) === "wide_main";
      if (Math.abs(savedZoomNum - currentZoomNum) > 0.01 && !sameWideSensor) {
        mismatchReasons.push(`lens_zoom changed (${savedZoomRaw} → ${currentZoomRaw})`);
      }
    } else if (savedZoomRaw.toLowerCase() !== currentZoomRaw.toLowerCase()) {
      mismatchReasons.push(`lens_zoom changed (${savedZoomRaw} → ${currentZoomRaw})`);
    }
  }

  if (mismatchReasons.length > 0) {
    return {
      state: "mismatch",
      cls: "b-warn",
      text: "Re-Calibrate",
      mismatchReasons,
    };
  }

  return {
    state: "calibrated",
    cls: "b-pass",
    text: `Rig Calibrated (±${rms.toFixed(2)} mm)`,
    mismatchReasons: [],
  };
}

export function buildRigCalExportPayload(result, context = {}, now = new Date()) {
  const { iso, dateStr } = isoDateString(now);
  const ctx = normalizeContext(context);
  const profileSlug = safeFileSlug(ctx.rig_profile || result?.rig_profile || "rig");
  const calibrationCopy = result && typeof result === "object" ? { ...result } : null;

  return {
    filename: `orbitscan-rig-calibration-${profileSlug}-${dateStr}.json`,
    payload: {
      schema_version: 1,
      exported_at: iso,
      rig_profile: ctx.rig_profile || String(result?.rig_profile || ""),
      phone_model: ctx.phone_model || String(result?.phone_model || ""),
      lens_zoom: ctx.lens_zoom !== "" ? ctx.lens_zoom : (result?.lens_zoom ?? ""),
      mat_preset: ctx.mat_preset || String(result?.mat_preset || ""),
      calibration: calibrationCopy,
    },
  };
}

function makeEl(tag, opts = null, ...children) {
  const node = document.createElement(tag);
  if (opts && typeof opts === "object") {
    if (opts.id) node.id = opts.id;
    if (opts.className) node.className = opts.className;
    if (opts.type) node.type = opts.type;
    if (opts.text !== undefined) node.textContent = String(opts.text);
    if (opts.value !== undefined) node.value = String(opts.value);
    if (opts.disabled !== undefined) node.disabled = Boolean(opts.disabled);
    if (opts.css) node.style.cssText = opts.css;
    if (opts.attrs && typeof opts.attrs === "object") {
      for (const [k, v] of Object.entries(opts.attrs)) {
        if (v !== undefined && v !== null && v !== false) {
          node.setAttribute(k, v === true ? "" : String(v));
        }
      }
    }
    if (opts.on && typeof opts.on === "object") {
      for (const [evName, fn] of Object.entries(opts.on)) {
        if (typeof fn === "function") node.addEventListener(evName, fn);
      }
    }
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    if (typeof child === "string" || typeof child === "number") {
      node.appendChild(document.createTextNode(String(child)));
    } else {
      node.appendChild(child);
    }
  }
  return node;
}

function makeBadge(cls, text, opts = {}) {
  return makeEl("span", {
    id: opts.id,
    className: `badge ${cls}`,
    text,
    attrs: opts.testId ? { "data-testid": opts.testId } : null,
  });
}

function triggerJsonDownload(filename, payload) {
  try {
    if (typeof document === "undefined" || typeof Blob === "undefined" || typeof URL === "undefined") {
      return false;
    }
    if (typeof URL.createObjectURL !== "function") return false;
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const href = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = href;
    link.download = filename;
    link.style.display = "none";
    document.body?.appendChild?.(link);
    link.click?.();
    link.remove?.();
    setTimeout(() => URL.revokeObjectURL?.(href), 1500);
    return true;
  } catch (_) {
    return false;
  }
}

function createInitialState(context = {}) {
  return {
    open: false,
    step: 0,
    context: normalizeContext(context),
    busy: false,
    aborted: false,
    progressPct: 0,
    progressText: "Ready to capture calibration poses.",
    errorMsg: "",
    errorStatus: 0,
    result: null,
  };
}

export function createRigCalWizardController({
  modalEl,
  openModalFn,
  closeModalFn,
  fetchFn,
  showToast,
  onSaved,
  getLiveState = null,
  onTorch = null,
  onFocusPlatter = null,
  onConnectPhone = null,
  onOpen = null,
  onClose = null,
} = {}) {
  let state = createInitialState();
  let activeRunId = 0;
  let live = null; // the live view's elements: made once, so a picture survives every redraw of the wizard

  function notify(title, body, tone = "info") {
    if (typeof showToast === "function") {
      showToast(title, body, tone);
    }
  }

  async function requestJson(url, options = undefined) {
    const activeFetch = typeof fetchFn === "function" ? fetchFn : globalThis.fetch;
    if (typeof activeFetch !== "function") {
      return {
        ok: false,
        status: 0,
        data: {},
        error: "Fetch API unavailable in this environment.",
      };
    }
    try {
      const res = await activeFetch(url, options);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const detail = data?.detail || data?.error || res.statusText || `HTTP ${res.status}`;
        return { ok: false, status: res.status, data, error: String(detail) };
      }
      return { ok: true, status: res.status, data, error: "" };
    } catch (err) {
      return {
        ok: false,
        status: 0,
        data: {},
        error: String(err?.message || "Network error contacting OrbitScan backend."),
      };
    }
  }

  function extractCalibrationResult(data) {
    if (!data || typeof data !== "object") return null;
    if (data.ok !== true) return null;
    let cal = null;
    if (data.rig_calibration && typeof data.rig_calibration === "object") {
      cal = data.rig_calibration;
    } else if (data.calibration && typeof data.calibration === "object") {
      cal = data.calibration;
    } else if (data.reprojection_rms_mm !== undefined || data.rms_mm !== undefined) {
      cal = data;
    }
    if (!cal) return null;
    const rms = extractRmsMm(cal);
    if (!Number.isFinite(rms) || rms < 0) return null;
    return { ...cal };
  }

  function formatBoundContextLine(ctx, result) {
    const profile = normalizeNonEmpty(ctx?.rig_profile || result?.rig_profile) || "unspecified";
    const phone = normalizeNonEmpty(ctx?.phone_model || result?.phone_model) || "unspecified";
    const zoomRaw = ctx?.lens_zoom !== "" ? ctx?.lens_zoom : result?.lens_zoom;
    const zoom = formatZoomLabel(zoomRaw) || "unspecified";
    const mat = normalizeNonEmpty(ctx?.mat_preset || result?.mat_preset) || "unspecified";
    return `Profile: ${profile} · Phone: ${phone} · Zoom: ${zoom} · Mat: ${mat}`;
  }

  function setProgress(pct, text) {
    const parsed = parseFiniteNumber(pct);
    if (Number.isFinite(parsed)) {
      state.progressPct = Math.max(0, Math.min(100, parsed));
    }
    if (text !== undefined) {
      state.progressText = String(text);
    }
    render();
    return cloneState(state);
  }

  function setResult(result, advanceToStep2 = true) {
    state.result = result && typeof result === "object" ? { ...result } : null;
    state.busy = false;
    if (state.result) {
      state.errorMsg = "";
      state.errorStatus = 0;
      if (advanceToStep2) {
        state.progressPct = 100;
        state.progressText = "Calibration solved.";
        state.step = 2;
      }
    }
    render();
    return cloneState(state);
  }

  function goToStep(stepIdx) {
    const target = Math.max(0, Math.min(RIG_CAL_STEP_TITLES.length - 1, Number(stepIdx) || 0));
    state.step = target;
    render();
    return cloneState(state);
  }

  async function startCalibration() {
    if (state.busy) return cloneState(state);
    const runId = activeRunId + 1;
    activeRunId = runId;
    state.aborted = false;
    state.busy = true;
    state.errorMsg = "";
    state.errorStatus = 0;
    state.result = null;
    state.step = 1;
    state.progressPct = 15;
    state.progressText = "Starting automated turntable capture and kinematic solve…";
    render();

    const body = {
      rig_profile: state.context.rig_profile,
      phone_model: state.context.phone_model,
      lens_zoom: state.context.lens_zoom,
      mat_preset: state.context.mat_preset,
    };

    const res = await requestJson("/api/rig/calibrate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });

    if (runId !== activeRunId || state.aborted) {
      return cloneState(state);
    }

    state.busy = false;

    if (!res.ok) {
      state.errorStatus = res.status || 0;
      if (res.status === 501) {
        state.errorMsg = `Rig calibration endpoint unavailable (HTTP 501): ${res.error}`;
      } else {
        state.errorMsg = `Calibration failed${res.status ? ` (HTTP ${res.status})` : ""}: ${res.error}`;
      }
      state.progressText = "Calibration halted due to error.";
      state.progressPct = 0;
      render();
      return cloneState(state);
    }

    const cal = extractCalibrationResult(res.data);
    if (!cal) {
      state.errorStatus = res.status || 0;
      state.errorMsg = "Calibration response did not include a valid measured reprojection RMS.";
      state.progressText = "Calibration did not produce a valid measurement.";
      state.progressPct = 0;
      render();
      return cloneState(state);
    }

    state.result = cal;
    state.progressPct = 100;
    state.progressText = "Calibration complete.";
    state.step = 2;
    render();
    return cloneState(state);
  }

  function applyLiveUpdate(calRun) {
    if (!calRun || typeof calRun !== "object") return cloneState(state);
    if (calRun.active === true) {
      state.aborted = false;
      state.busy = true;
      if (state.step < 1 && state.open) state.step = 1;
      const pct = parseFiniteNumber(calRun.pct);
      if (Number.isFinite(pct)) {
        state.progressPct = Math.max(0, Math.min(100, pct));
      }
      if (calRun.message) {
        state.progressText = String(calRun.message);
      } else {
        const shot = parseFiniteNumber(calRun.shot_index ?? calRun.completed_shots);
        const total = parseFiniteNumber(calRun.total_shots);
        const markers = parseFiniteNumber(calRun.last_detected_markers);
        if (Number.isFinite(shot) && Number.isFinite(total) && total > 0) {
          const markerSuffix = Number.isFinite(markers) && markers > 0 ? ` · ${markers} markers` : "";
          state.progressText = `Shot ${Math.round(shot)}/${Math.round(total)}${markerSuffix}`;
        }
      }
      render();
      return cloneState(state);
    }
    if (calRun.phase === "done" && calRun.rig_calibration && typeof calRun.rig_calibration === "object") {
      if (!state.aborted) {
        setResult(calRun.rig_calibration, true);
      }
      return cloneState(state);
    }
    if (calRun.phase === "aborted" || calRun.phase === "error") {
      state.busy = false;
      if (!state.errorMsg && calRun.message) {
        state.errorMsg = String(calRun.message);
      }
      if (calRun.message) state.progressText = String(calRun.message);
      state.progressPct = 0;
      render();
    }
    return cloneState(state);
  }

  async function triggerEmergencyStop() {
    activeRunId += 1;
    state.aborted = true;
    state.busy = false;
    state.errorStatus = 0;
    state.errorMsg = "Emergency Stop triggered — calibration aborted. Motion stopped.";
    state.progressText = "Aborted by Emergency Stop.";
    render();

    let res = await requestJson("/api/rig/calibrate/stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    if (!res.ok && res.status === 404) {
      res = await requestJson("/api/rig/jog", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ stop: true }),
      });
    }

    if (res.ok) {
      notify("Emergency Stop", "Rig motion stop sent and calibration aborted.", "warn");
    } else {
      state.errorMsg = `Emergency Stop triggered (calibration aborted), stop command error: ${res.error}`;
      notify("Emergency Stop Error", res.error || "Failed to send stop command.", "fail");
      render();
    }
    return cloneState(state);
  }

  function exportResult() {
    const built = buildRigCalExportPayload(state.result, state.context);
    const downloaded = triggerJsonDownload(built.filename, built.payload);
    if (downloaded) {
      notify("Calibration Exported", built.filename, "pass");
    }
    return { ...built, downloaded };
  }

  function saveAndDone() {
    if (typeof onSaved === "function") {
      onSaved(
        state.result ? { ...state.result } : null,
        { ...state.context }
      );
    }
    close();
  }

  function renderErrorBanner() {
    if (!state.errorMsg) return null;
    const retryBtn = makeEl("button", {
      type: "button",
      className: "sm primary",
      text: "Retry Calibration",
      attrs: { "data-testid": "rig-cal-retry-btn" },
      on: { click: () => startCalibration() },
    });
    const backStep0Btn =
      state.step !== 0
        ? makeEl("button", {
            type: "button",
            className: "sm ghost",
            text: "Return to Step 1",
            attrs: { "data-testid": "rig-cal-back-target-btn" },
            on: { click: () => goToStep(0) },
          })
        : null;

    return makeEl(
      "div",
      {
        className: "b-fail",
        attrs: { role: "alert", "data-testid": "rig-cal-error-banner" },
        css: "margin-top:10px;padding:10px 12px;border-radius:8px;border:1px solid var(--border);display:flex;flex-direction:column;gap:8px;font-size:12.5px;",
      },
      makeEl("div", { text: state.errorMsg }),
      makeEl("div", { css: "display:flex;gap:8px;flex-wrap:wrap;" }, backStep0Btn, retryBtn)
    );
  }

  function buildLiveView() {
    const canvas = makeEl("canvas", {
      id: "rigCalLiveCanvas",
      attrs: { "data-testid": "rig-cal-live-view", role: "img", "aria-label": "Live view from your iPhone camera" },
    });
    const reticle = makeEl(
      "div",
      { id: "rigCalReticle", className: "platter-reticle", attrs: { "data-testid": "rig-cal-reticle", "aria-hidden": "true" } },
      ["ring r1", "ring r2", "ring r3", "line h", "line v"].map((cls) => makeEl("i", { className: cls }))
    );
    const hint = makeEl("div", { id: "rigCalReticleHint", className: "rig-cal-live-hint", text: "Center platter in reticle" });
    const emptyText = makeEl("div", {});
    const connect = makeEl("button", {
      id: "btnRigCalConnectPhone",
      type: "button",
      className: "sm primary",
      text: "Connect iPhone in Rig & Defaults",
      attrs: { "data-testid": "rig-cal-connect-phone-btn" },
      on: { click: () => onConnectPhone?.() },
    });
    const empty = makeEl("div", { className: "rig-cal-live-empty", attrs: { "data-testid": "rig-cal-live-empty" } }, emptyText, connect);
    const torch = makeEl("button", {
      id: "btnRigCalTorch",
      type: "button",
      className: "sm ghost",
      text: "🔦 Torch",
      attrs: { "data-testid": "rig-cal-torch-btn", "aria-pressed": "false" },
      on: { click: () => { onTorch?.(); syncLive(); } },
    });
    const focus = makeEl("button", {
      id: "btnRigCalFocus",
      type: "button",
      className: "sm ghost",
      text: "🎯 Focus Platter",
      attrs: { "data-testid": "rig-cal-focus-btn", "aria-pressed": "false" },
      on: { click: () => { onFocusPlatter?.(); syncLive(); } },
    });
    const root = makeEl(
      "div",
      { className: "rig-cal-live" },
      makeEl("div", { className: "rig-cal-live-stage" }, canvas, reticle, hint, empty),
      makeEl("div", { className: "rig-cal-live-actions" }, torch, focus)
    );
    return { root, canvas, hint, empty, emptyText, connect, torch, focus };
  }

  function renderLiveView() {
    if (!live) live = buildLiveView();
    syncLive();
    return live.root;
  }

  /** Show whether the camera is on, and what the phone can do. */
  function syncLive() {
    if (!live) return;
    const st = (typeof getLiveState === "function" && getLiveState()) || {};
    const streaming = Boolean(st.streaming);
    live.empty.hidden = streaming;
    live.hint.hidden = !streaming;
    live.canvas.style.opacity = streaming ? "1" : "0";
    live.emptyText.textContent = !st.phoneConnected
      ? "No live view yet. Connect your iPhone to see the platter here and center it."
      : st.liveViewSupported ? "Waiting for the camera…" : "This iPhone app has no live view. Update it to see the platter here.";
    live.connect.hidden = Boolean(st.phoneConnected);
    live.torch.disabled = !st.torchAvailable;
    live.torch.textContent = st.torchOn ? "🔦 Torch On" : "🔦 Torch";
    live.torch.setAttribute("aria-pressed", String(Boolean(st.torchOn)));
    live.focus.disabled = !st.focusSupported || Boolean(st.focusBusy);
    live.focus.textContent = st.focusBusy ? "🎯 Focusing…" : st.focusLocked ? "🎯 Focus Locked" : "🎯 Focus Platter";
    live.focus.setAttribute("aria-pressed", String(Boolean(st.focusLocked)));
  }

  /** Mirror one camera frame while the wizard is open. */
  function drawLiveFrame(bitmap) {
    if (!live || !state.open || !bitmap || typeof live.canvas.getContext !== "function") return false;
    if (live.canvas.width !== bitmap.width || live.canvas.height !== bitmap.height) {
      live.canvas.width = bitmap.width;
      live.canvas.height = bitmap.height;
    }
    live.canvas.getContext("2d").drawImage(bitmap, 0, 0);
    return true;
  }

  function renderHeader() {
    const closeBtn = makeEl("button", {
      type: "button",
      className: "sm ghost",
      text: "Close",
      attrs: { "aria-label": "Close calibration wizard" },
      on: { click: () => close() },
    });

    return makeEl(
      "div",
      { className: "modal-head", css: "flex-wrap:wrap;gap:10px;" },
      makeEl(
        "div",
        { css: "display:flex;align-items:center;gap:10px;flex-wrap:wrap;min-width:0;flex:1 1 auto;" },
        makeEl("h3", {
          text: "AutoRig Kinematic Calibration",
          css: "margin:0;font-size:16px;font-weight:800;",
        }),
        makeBadge("b-muted", state.context.rig_profile || "AutoRig")
      ),
      closeBtn
    );
  }

  function renderStepper() {
    const pills = RIG_CAL_STEP_TITLES.map((title, idx) => {
      const active = idx === state.step;
      const cls = active ? "b-a" : idx < state.step ? "b-pass" : "b-muted";
      return makeEl("span", {
        className: `badge ${cls}`,
        text: title,
        attrs: { "aria-current": active ? "step" : undefined },
        css: "padding:4px 8px;font-size:11.5px;",
      });
    });

    return makeEl(
      "div",
      {
        css: "display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:10px 18px;border-bottom:1px solid var(--border);background:rgba(15,23,42,0.45);",
        attrs: { role: "navigation", "aria-label": "Calibration steps" },
      },
      pills
    );
  }

  function renderStep0() {
    const phone = normalizeNonEmpty(state.context.phone_model) || "Not specified";
    const zoom = formatZoomLabel(state.context.lens_zoom);
    const phoneChipText = zoom ? `Phone: ${phone} · ${zoom}` : `Phone: ${phone}`;
    const mat = normalizeNonEmpty(state.context.mat_preset) || "Not specified";

    return makeEl(
      "div",
      { css: "display:flex;flex-direction:column;gap:12px;" },
      makeEl("p", {
        text: "Lay the calibration mat flat on the turntable platter, center it in the reticle, then securely mount the iPhone on the AutoRig arm before starting. Calibration runs in its own isolated workspace — no photos are saved to any scan project.",
        css: "margin:0;font-size:13px;line-height:1.5;color:var(--text);",
      }),
      renderLiveView(),
      makeEl(
        "div",
        { css: "display:flex;gap:8px;flex-wrap:wrap;" },
        makeBadge("b-muted", phoneChipText, { id: "rigCalPhoneChip" }),
        makeBadge("b-muted", `Mat: ${mat}`, { id: "rigCalMatChip" })
      ),
      makeEl(
        "div",
        { css: "margin-top:4px;display:flex;align-items:center;gap:10px;flex-wrap:wrap;" },
        makeEl("button", {
          id: "btnRigCalStart",
          type: "button",
          className: "primary",
          text: "Start 30s Calibration",
          disabled: state.busy,
          attrs: { "data-testid": "rig-cal-start-btn" },
          css: "min-height:42px;font-weight:700;",
          on: { click: () => startCalibration() },
        })
      ),
      renderErrorBanner()
    );
  }

  function renderStep1() {
    const pct = Math.max(0, Math.min(100, Number(state.progressPct) || 0));
    return makeEl(
      "div",
      { css: "display:flex;flex-direction:column;gap:12px;" },
      makeEl("p", {
        text: "Keep hands and cables clear of the turntable and elevation arm while poses are captured and solved.",
        css: "margin:0;font-size:12.5px;color:var(--muted);",
      }),
      renderLiveView(),
      makeEl(
        "div",
        {
          css: "width:100%;height:12px;border-radius:999px;background:rgba(148,163,184,0.2);overflow:hidden;border:1px solid var(--border);",
        },
        makeEl("div", {
          id: "rigCalProgressFill",
          className: "progress-fill",
          css: `height:100%;width:${pct}%;transition:width 0.25s ease;`,
        })
      ),
      makeEl("div", {
        id: "rigCalPoseProgress",
        text: state.progressText,
        attrs: { role: "status", "aria-live": "polite" },
        css: "font-size:13px;font-weight:600;color:var(--text);",
      }),
      renderErrorBanner()
    );
  }

  function renderStep2() {
    const rms = extractRmsMm(state.result);
    const baseVerdict = classifyRigCalRms(rms);
    const rawStatus = normalizeNonEmpty(state.result?.status).toLowerCase();
    const verdict =
      rawStatus === "green"
        ? { cls: "b-pass", label: "High Precision", passed: true, rmsText: baseVerdict.rmsText }
        : rawStatus === "amber"
          ? { cls: "b-warn", label: "Acceptable", passed: true, rmsText: baseVerdict.rmsText }
          : rawStatus === "fail"
            ? { cls: "b-fail", label: "Re-Calibrate Recommended", passed: false, rmsText: baseVerdict.rmsText }
            : baseVerdict;
    const poseCount = extractPoseCount(state.result);
    const contextLine = formatBoundContextLine(state.context, state.result);
    const solvedF35 = parseFiniteNumber(state.result?.solved_intrinsics?.focal_35mm_equiv);
    const rawPolarity = normalizeNonEmpty(state.result?.marker_polarity || state.result?.solved_intrinsics?.marker_polarity);
    const polarityLabel = rawPolarity === "inverted"
      ? "Inverted White-on-Black"
      : rawPolarity === "standard"
        ? "Standard Black-on-White"
        : "";
    const layoutLabel = normalizeNonEmpty(state.result?.mat_layout || state.result?.solved_intrinsics?.mat_layout);
    const kinSurfMm = parseFiniteNumber(state.result?.kinematic_surface_rms_mm);
    const kinReproj4k = parseFiniteNumber(state.result?.kinematic_reproj_rms_4k_px);
    const rotRmsDeg = parseFiniteNumber(state.result?.rotation_rms_deg);
    const camCenterRmsMm = parseFiniteNumber(state.result?.rms_mm);
    const armAngleScale = parseFiniteNumber(state.result?.elevation_arm?.angle_scale);
    const armSagCos = parseFiniteNumber(state.result?.elevation_arm?.sag_cos_deg);
    const armScaleNote = normalizeNonEmpty(state.result?.arm_scale_note);
    const slipWarning = normalizeNonEmpty(state.result?.turntable_slip_warning);
    const metricParts = [];
    if (Number.isFinite(kinSurfMm)) metricParts.push(`Surface RMS ±${kinSurfMm.toFixed(2)} mm`);
    if (Number.isFinite(kinReproj4k)) metricParts.push(`2D Reproj ${kinReproj4k.toFixed(2)} px @4K`);
    if (Number.isFinite(rotRmsDeg)) metricParts.push(`Rot RMS ${rotRmsDeg.toFixed(2)}°`);
    if (Number.isFinite(camCenterRmsMm)) metricParts.push(`Cam Center RMS ±${camCenterRmsMm.toFixed(2)} mm`);
    if (Number.isFinite(armAngleScale)) metricParts.push(`Arm Scale ${armAngleScale.toFixed(4)}×`);
    if (Number.isFinite(armSagCos) && Math.abs(armSagCos) >= 0.1) metricParts.push(`Arm Sag ${armSagCos.toFixed(1)}°`);

    return makeEl(
      "div",
      {
        id: "rigCalResultCard",
        css: "display:flex;flex-direction:column;gap:10px;padding:14px;border-radius:10px;border:1px solid var(--border);background:rgba(15,23,42,0.55);",
      },
      makeEl(
        "div",
        { css: "display:flex;align-items:center;gap:10px;flex-wrap:wrap;" },
        makeBadge(verdict.cls, `${verdict.label} (${verdict.rmsText})`, {
          testId: "rig-cal-rms-badge",
        }),
        poseCount !== null
          ? makeBadge("b-muted", `Poses: ${poseCount}`, { testId: "rig-cal-pose-count" })
          : null,
        Number.isFinite(solvedF35) && solvedF35 > 0
          ? makeBadge("b-muted", `Lens: ${solvedF35.toFixed(1)} mm eq`, { testId: "rig-cal-focal-badge" })
          : null,
        polarityLabel
          ? makeBadge("b-muted", polarityLabel, { testId: "rig-cal-polarity-badge" })
          : null
      ),
      makeEl("div", {
        text: `Measured reprojection RMS: ${verdict.rmsText}`,
        css: "font-size:13.5px;font-weight:700;color:var(--text);",
      }),
      metricParts.length > 0
        ? makeEl("div", {
            text: metricParts.join(" · "),
            attrs: { "data-testid": "rig-cal-kinematic-metrics" },
            css: "font-size:12px;color:var(--text);opacity:0.92;",
          })
        : null,
      armScaleNote
        ? makeEl("div", {
            text: armScaleNote,
            attrs: { "data-testid": "rig-cal-arm-scale-note" },
            css: "font-size:12px;color:var(--warn, #fbbf24);",
          })
        : null,
      slipWarning
        ? makeEl("div", {
            text: slipWarning,
            className: "b-fail",
            attrs: { role: "alert", "data-testid": "rig-cal-slip-warning" },
            css: "padding:8px 10px;border-radius:8px;border:1px solid var(--border);font-size:12px;line-height:1.4;",
          })
        : null,
      layoutLabel
        ? makeEl("div", {
            text: `Detected platter layout: ${layoutLabel}`,
            css: "font-size:12px;color:var(--text);opacity:0.9;",
          })
        : null,
      makeEl("div", {
        text: contextLine,
        css: "font-size:12px;color:var(--muted);",
      }),
      makeEl(
        "div",
        { css: "display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:4px;" },
        makeEl("button", {
          type: "button",
          className: "sm ghost",
          text: "Export JSON",
          attrs: { "data-testid": "rig-cal-export-btn" },
          on: { click: () => exportResult() },
        }),
        makeEl("button", {
          id: "btnRigCalDone",
          type: "button",
          className: "emerald",
          text: "Save & Done",
          attrs: { "data-testid": "rig-cal-done-btn" },
          css: "min-height:40px;font-weight:700;",
          on: { click: () => saveAndDone() },
        })
      )
    );
  }

  function renderCurrentStep() {
    switch (state.step) {
      case 0:
        return renderStep0();
      case 1:
        return renderStep1();
      case 2:
        return renderStep2();
      default:
        return renderStep0();
    }
  }

  function renderFooter() {
    const estopBtn =
      state.step === 1
        ? makeEl("button", {
            id: "btnRigCalEstop",
            type: "button",
            className: "danger",
            text: "■ EMERGENCY STOP",
            attrs: {
              "data-testid": "rig-cal-estop-btn",
              "aria-label": "Emergency Stop rig calibration",
            },
            css: "min-height:44px;font-weight:800;letter-spacing:0.03em;",
            on: { click: () => triggerEmergencyStop() },
          })
        : null;

    const backBtn =
      state.step > 0 && state.step < 2
        ? makeEl("button", {
            type: "button",
            className: "sm ghost",
            text: "← Back",
            disabled: state.busy,
            attrs: { "data-testid": "rig-cal-back-btn" },
            on: { click: () => goToStep(0) },
          })
        : null;

    const rightControls =
      state.step === 2
        ? makeEl("button", {
            type: "button",
            className: "sm ghost",
            text: "Re-Run Calibration",
            attrs: { "data-testid": "rig-cal-rerun-btn" },
            on: { click: () => goToStep(0) },
          })
        : backBtn;

    return makeEl(
      "div",
      {
        css: "position:sticky;bottom:0;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:12px 18px;border-top:1px solid var(--border);background:#0e1625;",
      },
      makeEl("div", { css: "display:flex;align-items:center;gap:10px;" }, estopBtn),
      makeEl("div", { css: "display:flex;align-items:center;gap:8px;" }, rightControls)
    );
  }

  function render() {
    if (!modalEl) return;
    const card = makeEl(
      "div",
      {
        className: "modal-card",
        css: "width:min(680px,94vw);max-height:90vh;overflow:auto;",
        attrs: {
          role: "dialog",
          "aria-modal": "true",
          "aria-label": "AutoRig Kinematic Calibration",
        },
      },
      renderHeader(),
      renderStepper(),
      makeEl(
        "div",
        {
          className: "modal-body",
          css: "display:flex;flex-direction:column;align-items:stretch;justify-content:flex-start;gap:4px;",
        },
        renderCurrentStep()
      ),
      renderFooter()
    );

    if (typeof modalEl.replaceChildren === "function") {
      modalEl.replaceChildren(card);
    } else {
      while (modalEl.firstChild) modalEl.removeChild(modalEl.firstChild);
      modalEl.appendChild(card);
    }
  }

  function open(context = {}) {
    activeRunId += 1;
    state = createInitialState(context);
    state.open = true;
    render();
    if (typeof openModalFn === "function") {
      openModalFn(modalEl, () => close());
    }
    onOpen?.();
    return cloneState(state);
  }

  function close() {
    if (state.open) onClose?.();
    activeRunId += 1;
    state.open = false;
    state.aborted = true;
    state.busy = false;
    if (typeof closeModalFn === "function") {
      closeModalFn(modalEl);
    }
  }

  return {
    open,
    close,
    getState: () => cloneState(state),
    drawLiveFrame,
    syncLive,
    startCalibration,
    applyLiveUpdate,
    triggerEmergencyStop,
    setProgress,
    setResult,
    exportResult,
  };
}
