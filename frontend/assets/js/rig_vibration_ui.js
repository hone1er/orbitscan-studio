// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Calibrate Arm Vibration & Input Shaping Modal Controller.
 * Strictly zero-build native ES module using createElement / createElementNS + textContent.
 * Zero innerHTML, zero external network assets.
 */

const SVG_NS = "http://www.w3.org/2000/svg";

const SHAPER_OPTIONS = [
  { value: "zvd", label: "ZVD (Recommended — strong suppression)" },
  { value: "ei", label: "EI (Wide notch ±25% tolerance)" },
  { value: "zv", label: "ZV (Fastest move)" },
  { value: "none", label: "Off (Unshaped soft-stop only)" },
];

function isFiniteNum(v) {
  if (v === null || v === undefined || v === "" || typeof v === "boolean") return false;
  const n = Number(v);
  return Number.isFinite(n);
}

function safeDoc(doc) {
  return doc || (typeof document !== "undefined" ? document : null);
}

function makeEl(doc, tag, opts = null, ...children) {
  const node = doc.createElement(tag);
  if (opts && typeof opts === "object") {
    if (opts.id) node.id = opts.id;
    if (opts.className) node.className = opts.className;
    if (opts.type) node.type = opts.type;
    if (opts.text !== undefined) node.textContent = String(opts.text);
    if (opts.value !== undefined) node.value = String(opts.value);
    if (opts.checked !== undefined) node.checked = Boolean(opts.checked);
    if (opts.disabled !== undefined) node.disabled = Boolean(opts.disabled);
    if (opts.css && node.style) node.style.cssText = opts.css;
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
      node.appendChild(doc.createTextNode(String(child)));
    } else {
      node.appendChild(child);
    }
  }
  return node;
}

function makeSvgEl(doc, tag, attrs = {}) {
  const node = doc.createElementNS
    ? doc.createElementNS(SVG_NS, tag)
    : doc.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    node.setAttribute(k, String(v));
  }
  return node;
}

export function formatVibrationBadge(profile, rigStatus = null) {
  const shaper = rigStatus?.input_shaper;
  const shType = typeof shaper?.type === "string" ? shaper.type.toLowerCase() : "none";
  const shFreq = isFiniteNum(shaper?.tt_freq_hz) ? Number(shaper.tt_freq_hz) : 0;
  if (shType !== "none" && shFreq >= 1.0) {
    return {
      cls: "b-pass",
      text: `Shaper ${shType.toUpperCase()} · ${shFreq.toFixed(1)} Hz`,
    };
  }
  const ttFreq = isFiniteNum(profile?.turntable?.freq_hz) ? Number(profile.turntable.freq_hz) : 0;
  const elFreq = isFiniteNum(profile?.elevation?.freq_hz) ? Number(profile.elevation.freq_hz) : 0;
  const freq = ttFreq >= 1.0 ? ttFreq : elFreq;
  if (freq >= 1.0) {
    const settle = isFiniteNum(profile?.recommended_shot_settle_ms)
      ? `${Math.round(Number(profile.recommended_shot_settle_ms))}ms`
      : "tuned";
    return {
      cls: "b-a",
      text: `Sway ${freq.toFixed(1)} Hz · ${settle}`,
    };
  }
  return {
    cls: "b-muted",
    text: "Tune Vibration",
  };
}

export function buildSpectrumSvg(doc, spectrum, peakHz = null) {
  const d = safeDoc(doc);
  const w = 420;
  const h = 110;
  const padL = 28;
  const padR = 12;
  const padT = 12;
  const padB = 22;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const svg = makeSvgEl(d, "svg", {
    viewBox: `0 0 ${w} ${h}`,
    width: "100%",
    height: String(h),
    role: "img",
    "aria-label": "Arm vibration FFT spectrum",
    "data-testid": "vib-spectrum-svg",
  });

  // Grid & axes
  svg.appendChild(makeSvgEl(d, "rect", {
    x: padL, y: padT, width: plotW, height: plotH,
    fill: "rgba(15,23,42,0.55)", stroke: "rgba(148,163,184,0.22)", rx: 4,
  }));

  const freqs = Array.isArray(spectrum?.freqs_hz) ? spectrum.freqs_hz.map(Number) : [];
  const pDb = Array.isArray(spectrum?.power_db) ? spectrum.power_db.map(Number) : [];
  const fMin = 0.5;
  const fMax = 15.0;
  const xFor = (f) => padL + ((Math.max(fMin, Math.min(fMax, f)) - fMin) / (fMax - fMin)) * plotW;
  const yFor = (db) => padT + (1 - (Math.max(-40, Math.min(0, db)) + 40) / 40) * plotH;

  for (const tick of [2, 4, 6, 8, 10, 12, 14]) {
    const x = xFor(tick);
    svg.appendChild(makeSvgEl(d, "line", {
      x1: x, y1: padT, x2: x, y2: padT + plotH,
      stroke: "rgba(148,163,184,0.12)", "stroke-width": 1,
    }));
    const lbl = makeSvgEl(d, "text", {
      x, y: h - 6, fill: "#94a3b8", "font-size": 9, "text-anchor": "middle",
    });
    lbl.textContent = `${tick}Hz`;
    svg.appendChild(lbl);
  }

  if (freqs.length >= 2 && freqs.length === pDb.length) {
    const pts = [];
    for (let i = 0; i < freqs.length; i++) {
      if (!Number.isFinite(freqs[i]) || !Number.isFinite(pDb[i])) continue;
      if (freqs[i] > fMax) break;
      pts.push(`${xFor(freqs[i]).toFixed(1)},${yFor(pDb[i]).toFixed(1)}`);
    }
    if (pts.length >= 2) {
      svg.appendChild(makeSvgEl(d, "polyline", {
        fill: "none",
        stroke: "#38bdf8",
        "stroke-width": 2,
        points: pts.join(" "),
      }));
    }
  } else {
    const empty = makeSvgEl(d, "text", {
      x: padL + plotW / 2, y: padT + plotH / 2 + 3,
      fill: "#64748b", "font-size": 11, "text-anchor": "middle",
    });
    empty.textContent = "Run vibration test to measure resonance spectrum";
    svg.appendChild(empty);
  }

  if (isFiniteNum(peakHz) && Number(peakHz) >= fMin && Number(peakHz) <= fMax) {
    const px = xFor(Number(peakHz));
    svg.appendChild(makeSvgEl(d, "line", {
      x1: px, y1: padT, x2: px, y2: padT + plotH,
      stroke: "#f59e0b", "stroke-width": 1.5, "stroke-dasharray": "3,2",
    }));
    const tag = makeSvgEl(d, "text", {
      x: Math.min(padL + plotW - 24, Math.max(padL + 24, px)),
      y: padT + 10,
      fill: "#fcd34d",
      "font-size": 10,
      "font-weight": 700,
      "text-anchor": "middle",
    });
    tag.textContent = `f₀ ${Number(peakHz).toFixed(2)} Hz`;
    svg.appendChild(tag);
  }

  return svg;
}

export function createRigVibrationController({
  modalEl,
  pillBtnEl = null,
  openModalFn = null,
  closeModalFn = null,
  fetchFn = null,
  showToast = null,
  getRigStatus = null,
  onUpdated = null,
  doc = null,
} = {}) {
  const d = safeDoc(doc);
  const state = {
    open: false,
    busy: false,
    pct: 0,
    phase: "idle",
    message: "Ready to measure arm sway using your mounted phone IMU.",
    errorMsg: "",
    testTurntable: true,
    testElevation: true,
    autoApply: true,
    selectedShaper: "zvd",
    shaperSupported: false,
    imuAvailable: false,
    phoneConnected: false,
    rigConnected: false,
    armHomed: false,
    inputShaper: { type: "none", tt_freq_hz: 0, elev_freq_hz: 0, damping: 0.05 },
    profile: null,
  };

  function notify(title, body, tone = "info") {
    if (typeof showToast === "function") showToast(title, body, tone);
  }

  async function reqJson(url, options = undefined) {
    const fn = typeof fetchFn === "function" ? fetchFn : globalThis.fetch;
    if (typeof fn !== "function") return { ok: false, status: 0, data: {}, error: "Fetch unavailable." };
    try {
      const res = await fn(url, options);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        return { ok: false, status: res.status, data, error: String(data?.detail || data?.error || `HTTP ${res.status}`) };
      }
      return { ok: true, status: res.status, data, error: "" };
    } catch (err) {
      return { ok: false, status: 0, data: {}, error: String(err?.message || "Network error.") };
    }
  }

  function syncPill() {
    if (!pillBtnEl) return;
    const rig = typeof getRigStatus === "function" ? getRigStatus() : null;
    const info = formatVibrationBadge(state.profile, rig || { input_shaper: state.inputShaper });
    pillBtnEl.className = `sm badge ${info.cls} rig-cal-pill-btn`;
    pillBtnEl.textContent = info.text;
  }

  function applyStatusPayload(data) {
    if (!data || typeof data !== "object") return;
    if (typeof data.shaper_supported === "boolean") state.shaperSupported = data.shaper_supported;
    if (typeof data.imu_available === "boolean") state.imuAvailable = data.imu_available;
    if (typeof data.phone_connected === "boolean") state.phoneConnected = data.phone_connected;
    if (typeof data.rig_connected === "boolean") state.rigConnected = data.rig_connected;
    if (typeof data.arm_homed === "boolean") state.armHomed = data.arm_homed;
    if (data.input_shaper && typeof data.input_shaper === "object") {
      state.inputShaper = { ...data.input_shaper };
    }
    if (data.saved_profile && typeof data.saved_profile === "object") {
      state.profile = data.saved_profile;
      if (data.saved_profile.recommended_shaper) {
        state.selectedShaper = String(data.saved_profile.recommended_shaper);
      }
    }
    if (data.vibration_run && typeof data.vibration_run === "object") {
      applyLiveUpdate(data.vibration_run);
    } else {
      syncPill();
      render();
    }
  }

  function applyLiveUpdate(run) {
    if (!run || typeof run !== "object") return;
    state.busy = Boolean(run.active);
    if (isFiniteNum(run.pct)) state.pct = Math.max(0, Math.min(100, Number(run.pct)));
    if (typeof run.phase === "string") state.phase = run.phase;
    if (typeof run.message === "string") state.message = run.message;
    if (run.phase === "error") state.errorMsg = state.message;
    else if (run.active || run.phase === "done") state.errorMsg = "";
    if (run.result && typeof run.result === "object") {
      state.profile = run.result;
      if (run.result.applied_shaper) state.inputShaper = { ...run.result.applied_shaper };
      if (run.result.recommended_shaper) state.selectedShaper = String(run.result.recommended_shaper);
    }
    syncPill();
    render();
  }

  async function refreshStatus() {
    const r = await reqJson("/api/rig/vibration/status");
    if (r.ok) applyStatusPayload(r.data);
    return r;
  }

  async function runCalibration() {
    if (state.busy) return;
    state.busy = true;
    state.errorMsg = "";
    state.pct = 5;
    state.message = "Starting vibration resonance test...";
    render();
    const r = await reqJson("/api/rig/vibration/calibrate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        test_turntable: state.testTurntable,
        test_elevation: state.testElevation,
        auto_apply: state.autoApply,
        verify_after: true,
      }),
    });
    state.busy = false;
    if (!r.ok) {
      state.errorMsg = r.error;
      state.message = r.error;
      notify("Vibration test failed", r.error, "warn");
      render();
      return r;
    }
    if (r.data?.profile) state.profile = r.data.profile;
    if (r.data?.rig_status?.input_shaper) state.inputShaper = { ...r.data.rig_status.input_shaper };
    if (r.data?.profile?.recommended_shaper) state.selectedShaper = String(r.data.profile.recommended_shaper);
    state.pct = 100;
    state.phase = "done";
    state.message = r.data?.profile?.applied_to_rig
      ? `Tuned & applied ${String(state.selectedShaper).toUpperCase()} Input Shaper.`
      : "Vibration profile measured & smart-settle delays saved.";
    syncPill();
    render();
    if (typeof onUpdated === "function") onUpdated(r.data?.profile, r.data?.rig_status);
    notify("Arm Vibration Complete", state.message, "ok");
    return r;
  }

  async function applyShaper() {
    const ttHz = Number(state.profile?.turntable?.freq_hz || state.inputShaper?.tt_freq_hz || 0);
    const elHz = Number(state.profile?.elevation?.freq_hz || state.inputShaper?.elev_freq_hz || 0);
    const damp = Number(state.profile?.turntable?.damping || state.inputShaper?.damping || 0.05);
    const r = await reqJson("/api/rig/vibration/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        shaper_type: state.selectedShaper,
        tt_freq_hz: ttHz,
        elev_freq_hz: elHz,
        damping: damp,
      }),
    });
    if (!r.ok) {
      state.errorMsg = r.error;
      notify("Could not apply Input Shaper", r.error, "warn");
      render();
      return r;
    }
    if (r.data?.input_shaper) state.inputShaper = { ...r.data.input_shaper };
    state.errorMsg = "";
    syncPill();
    render();
    if (typeof onUpdated === "function") onUpdated(state.profile, r.data?.rig_status);
    notify("Input Shaper Applied", `${String(state.selectedShaper).toUpperCase()} active on rig.`, "ok");
    return r;
  }

  async function stopRun() {
    const r = await reqJson("/api/rig/vibration/stop", { method: "POST" });
    state.busy = false;
    state.message = "Stopped.";
    render();
    return r;
  }

  function renderMetricCard(label, val, sub = "") {
    return makeEl(d, "div", {
      css: "padding:8px 10px;border-radius:8px;background:rgba(15,23,42,0.55);border:1px solid rgba(148,163,184,0.18);",
    },
    makeEl(d, "div", { css: "font-size:10.5px;color:#94a3b8;text-transform:uppercase;letter-spacing:0.04em;", text: label }),
    makeEl(d, "div", { css: "font-size:15px;font-weight:700;color:#e2e8f0;margin-top:2px;", text: val }),
    sub ? makeEl(d, "div", { css: "font-size:10.5px;color:#64748b;margin-top:2px;", text: sub }) : null);
  }

  function render() {
    if (!modalEl || !d) return;
    const prof = state.profile;
    const tt = prof?.turntable || null;
    const elInfo = prof?.elevation || null;
    const primary = tt || elInfo;
    const ver = prof?.verification || null;

    const header = makeEl(d, "div", {
      css: "display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:12px;",
    },
    makeEl(d, "div", null,
      makeEl(d, "h3", { css: "margin:0;font-size:16px;color:#f8fafc;", text: "Calibrate Arm Vibration" }),
      makeEl(d, "div", {
        css: "font-size:12px;color:#94a3b8;margin-top:2px;",
        text: "Measures arm sway resonance using your mounted phone IMU and tunes Klipper-style Input Shaping.",
      })),
    makeEl(d, "button", {
      type: "button", className: "sm ghost", text: "Close",
      attrs: { "data-testid": "vib-close-btn" },
      on: { click: () => close() },
    }));

    const banners = [];
    if (!state.shaperSupported) {
      banners.push(makeEl(d, "div", {
        attrs: { "data-testid": "vib-legacy-fw-banner" },
        css: "padding:8px 10px;border-radius:8px;background:rgba(245,158,11,0.12);border:1px solid rgba(245,158,11,0.38);font-size:11.5px;color:#fcd34d;margin-bottom:10px;",
        text: "Smart-settle + live IMU shutter gate are active immediately. Flash ESP32 firmware v0.3.1+ to unlock on-rig ZVD/EI Input Shaping.",
      }));
    }
    if (!state.imuAvailable && state.rigConnected) {
      banners.push(makeEl(d, "div", {
        attrs: { "data-testid": "vib-imu-tip" },
        css: "padding:8px 10px;border-radius:8px;background:rgba(56,189,248,0.10);border:1px solid rgba(56,189,248,0.35);font-size:11.5px;color:#bae6fd;margin-bottom:10px;",
        text: "Phone IMU not streaming yet: open the OrbitScan Capture page on your iPhone and tap \"Tilt: Tap to Enable\" to grant Motion access.",
      }));
    }
    if (state.errorMsg) {
      banners.push(makeEl(d, "div", {
        attrs: { role: "alert", "data-testid": "vib-error-banner" },
        css: "padding:8px 10px;border-radius:8px;background:rgba(239,68,68,0.12);border:1px solid rgba(239,68,68,0.45);font-size:11.5px;color:#fecaca;margin-bottom:10px;",
        text: state.errorMsg,
      }));
    }

    const optsRow = makeEl(d, "div", {
      css: "display:flex;flex-wrap:wrap;gap:12px;margin-bottom:12px;font-size:12px;color:#cbd5e1;",
    },
    makeEl(d, "label", { css: "display:flex;align-items:center;gap:6px;cursor:pointer;" },
      makeEl(d, "input", {
        type: "checkbox", checked: state.testTurntable, disabled: state.busy,
        css: "width:auto;",
        on: { change: (ev) => { state.testTurntable = Boolean(ev.target.checked); } },
      }),
      "Turntable (+25° / -25°)"),
    makeEl(d, "label", { css: "display:flex;align-items:center;gap:6px;cursor:pointer;" },
      makeEl(d, "input", {
        type: "checkbox", checked: state.testElevation, disabled: state.busy,
        css: "width:auto;",
        on: { change: (ev) => { state.testElevation = Boolean(ev.target.checked); } },
      }),
      "Elevation Arm (±6°)"),
    makeEl(d, "label", { css: "display:flex;align-items:center;gap:6px;cursor:pointer;" },
      makeEl(d, "input", {
        type: "checkbox", checked: state.autoApply, disabled: state.busy,
        css: "width:auto;",
        on: { change: (ev) => { state.autoApply = Boolean(ev.target.checked); } },
      }),
      "Apply tuned shaper automatically"));

    const progBar = makeEl(d, "div", {
      css: "height:6px;border-radius:999px;background:rgba(148,163,184,0.2);overflow:hidden;margin-bottom:6px;",
    },
    makeEl(d, "div", {
      css: `height:100%;width:${Math.round(state.pct)}%;background:linear-gradient(90deg,#38bdf8,#10b981);transition:width 0.2s ease;`,
    }));

    const statusLine = makeEl(d, "div", {
      attrs: { "data-testid": "vib-status-text" },
      css: "font-size:12px;color:#cbd5e1;margin-bottom:12px;",
      text: state.message,
    });

    const actionRow = makeEl(d, "div", {
      css: "display:flex;gap:8px;margin-bottom:14px;",
    },
    makeEl(d, "button", {
      type: "button", className: "primary",
      disabled: state.busy,
      attrs: { "data-testid": "vib-run-btn" },
      text: state.busy ? "Measuring..." : "Run Vibration Test (~20s)",
      on: { click: () => runCalibration() },
    }),
    makeEl(d, "button", {
      type: "button", className: "danger sm",
      disabled: !state.busy,
      attrs: { "data-testid": "vib-stop-btn" },
      text: "Emergency Stop",
      on: { click: () => stopRun() },
    }));

    const grid = makeEl(d, "div", {
      css: "display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-bottom:12px;",
    },
    renderMetricCard(
      "Resonance f₀",
      primary && isFiniteNum(primary.freq_hz) ? `${Number(primary.freq_hz).toFixed(2)} Hz` : "--",
      elInfo && isFiniteNum(elInfo.freq_hz) ? `Arm ${Number(elInfo.freq_hz).toFixed(2)} Hz` : "",
    ),
    renderMetricCard(
      "Damping ζ",
      primary && isFiniteNum(primary.damping) ? Number(primary.damping).toFixed(3) : "--",
      primary?.recommended_shaper ? `Rec: ${String(primary.recommended_shaper).toUpperCase()}` : "",
    ),
    renderMetricCard(
      "Peak Sway",
      primary && isFiniteNum(primary.peak_gyro_deg_s) ? `${Number(primary.peak_gyro_deg_s).toFixed(2)}°/s` : "--",
      primary?.snr ? `SNR ${Number(primary.snr).toFixed(1)}×` : "",
    ),
    renderMetricCard(
      "Smart Settle",
      isFiniteNum(prof?.recommended_shot_settle_ms) ? `${Math.round(Number(prof.recommended_shot_settle_ms))} ms` : "--",
      ver && isFiniteNum(ver.measured_reduction_pct)
        ? `Measured -${Number(ver.measured_reduction_pct).toFixed(0)}%`
        : (primary && isFiniteNum(primary.predicted_reduction_pct) ? `Est -${Number(primary.predicted_reduction_pct).toFixed(0)}%` : ""),
    ));

    const spectrumWrap = makeEl(d, "div", {
      css: "margin-bottom:12px;",
    }, buildSpectrumSvg(d, primary?.spectrum || null, primary?.freq_hz ?? null));

    const selectEl = makeEl(d, "select", {
      attrs: { "data-testid": "vib-shaper-select", "aria-label": "Input Shaper Preset" },
      css: "flex:1;",
      on: { change: (ev) => { state.selectedShaper = String(ev.target.value); } },
    },
    SHAPER_OPTIONS.map((opt) => makeEl(d, "option", {
      value: opt.value,
      text: opt.label,
      attrs: opt.value === state.selectedShaper ? { selected: true } : null,
    })));
    selectEl.value = state.selectedShaper;

    const applyRow = makeEl(d, "div", {
      css: "display:flex;gap:8px;align-items:center;",
    },
    selectEl,
    makeEl(d, "button", {
      type: "button", className: "emerald sm",
      disabled: state.busy || !state.shaperSupported,
      attrs: { "data-testid": "vib-apply-btn" },
      text: "Apply to Rig",
      on: { click: () => applyShaper() },
    }));

    const card = makeEl(d, "div", {
      className: "modal-card",
      css: "max-width:560px;width:95vw;padding:18px 20px;border-radius:14px;background:#0f172a;border:1px solid rgba(148,163,184,0.28);box-shadow:0 24px 64px rgba(0,0,0,0.6);",
    }, header, ...banners, optsRow, progBar, statusLine, actionRow, grid, spectrumWrap, applyRow);

    modalEl.replaceChildren(card);
  }

  function open() {
    state.open = true;
    const rig = typeof getRigStatus === "function" ? getRigStatus() : null;
    if (rig) {
      state.rigConnected = Boolean(rig.connected);
      state.armHomed = Boolean(rig.arm_homed);
      state.shaperSupported = Boolean(rig.shaper_supported);
      if (rig.input_shaper && typeof rig.input_shaper === "object") {
        state.inputShaper = { ...rig.input_shaper };
      }
    }
    render();
    if (typeof openModalFn === "function" && modalEl) openModalFn(modalEl);
    refreshStatus();
  }

  function close() {
    state.open = false;
    if (typeof closeModalFn === "function" && modalEl) closeModalFn(modalEl);
  }

  return {
    open,
    close,
    render,
    refreshStatus,
    runCalibration,
    applyShaper,
    stopRun,
    applyLiveUpdate,
    syncPill,
    getState: () => ({ ...state, inputShaper: { ...state.inputShaper } }),
  };
}
