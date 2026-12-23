// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Guided Compact & AutoRig XL Bench Commissioning Wizard.
 * Strictly zero-build native ES module using createElement + textContent / replaceChildren.
 */

export const BENCH_HONESTY_DEFAULT = "CAD & Simulation Verified · Not Yet Physically Bench-Tested";
export const BENCH_BUCK_MIN_V = 4.90;
export const BENCH_BUCK_MAX_V = 5.10;

export const BENCH_STEP_TITLES = [
  "Step 0: Safety Gate",
  "Step 1: Buck Converter Voltage",
  "Step 2: GPIO 14 & GPIO 27 Inputs",
  "Step 3: Optional 1602A I2C LCD",
  "Step 4: -2° Elevation Direction Probe",
  "Step 5: 3°/s Arm Homing",
  "Step 6: 360° Spin & Sign-Off",
];

const SIGNOFF_STORAGE_KEY = "orbitscan.benchSignoff.v1";
const POLL_INTERVAL_MS = 1200;
const POLLED_STEPS = new Set([2, 3, 5]);
const MOTION_STEPS = new Set([4, 5, 6]);

function normalizeProfile(raw) {
  const val = String(raw || "").trim().toLowerCase();
  if (val === "autorig_xl" || val === "xl_450" || val === "xl") return "autorig_xl";
  return "compact";
}

function safeFileSlug(raw) {
  const clean = String(raw || "compact").trim().toLowerCase().replace(/[^a-z0-9_-]+/g, "-");
  return clean.replace(/^-+|-+$/g, "") || "compact";
}

function isoDateString(now) {
  const dt = now instanceof Date && !Number.isNaN(now.getTime()) ? now : new Date();
  return { iso: dt.toISOString(), dateStr: dt.toISOString().slice(0, 10) };
}

function createInitialState(profile = "compact") {
  return {
    open: false,
    step: 0,
    rigProfile: normalizeProfile(profile),
    safetyGate: {
      usbUnplugged: false,
      phoneOffArmClear: false,
    },
    buckVoltageV: "",
    gpio14Verified: false,
    gpio27Verified: false,
    gpio27BaselineSeq: null,
    lcdStatus: "pending",
    lcdTestSent: false,
    probe: {
      status: "pending",
      passed: false,
      needsInvertHint: false,
      guidance: "",
      attempts: 0,
    },
    elevDirInvert: false,
    armHomed: false,
    homeCommandSent: false,
    homeConfirmed: false,
    spinStatus: "pending",
    spinCommandSent: false,
    notes: "",
    localSignoffDate: "",
    telemetry: {
      connected: false,
      fw_version: "",
      rig_profile: "",
      arm_homed: false,
      home_switch_triggered: false,
      button_pressed: false,
      button_trigger_seq: 0,
      display_detected: false,
      display_info: null,
      elev_dir_invert: false,
    },
    lastActionMsg: "",
    lastActionTone: "muted",
    busy: false,
  };
}

export function readLocalSignoff(rigProfile) {
  try {
    if (typeof localStorage === "undefined" || !localStorage?.getItem) return "";
    const raw = localStorage.getItem(SIGNOFF_STORAGE_KEY);
    if (!raw) return "";
    const parsed = JSON.parse(raw);
    const entry = parsed && typeof parsed === "object" ? parsed[rigProfile] : null;
    if (
      entry &&
      entry.overall_pass === true &&
      typeof entry.date === "string" &&
      /^\d{4}-\d{2}-\d{2}$/.test(entry.date)
    ) {
      return entry.date;
    }
  } catch (_) {
    // Ignore storage unavailability or corrupted local entries.
  }
  return "";
}

function writeLocalSignoff(rigProfile, dateStr, overallPass) {
  try {
    if (typeof localStorage === "undefined" || !localStorage?.setItem) return false;
    let map = {};
    try {
      const existing = localStorage.getItem(SIGNOFF_STORAGE_KEY);
      if (existing) {
        const parsed = JSON.parse(existing);
        if (parsed && typeof parsed === "object") map = parsed;
      }
    } catch (_) {
      map = {};
    }
    map[rigProfile] = {
      date: dateStr,
      overall_pass: Boolean(overallPass),
      hardware_status_note: BENCH_HONESTY_DEFAULT,
    };
    localStorage.setItem(SIGNOFF_STORAGE_KEY, JSON.stringify(map));
    return true;
  } catch (_) {
    return false;
  }
}

export function isSafetyGateSatisfied(gate) {
  return Boolean(gate && gate.usbUnplugged === true && gate.phoneOffArmClear === true);
}

export function evaluateBuckVoltage(rawValue) {
  const emptyResult = {
    valid: false,
    inRange: false,
    cls: "b-muted",
    text: "Enter multimeter voltage (target 5.00 V ±0.10 V)",
  };
  if (rawValue === null || rawValue === undefined) return emptyResult;
  if (typeof rawValue === "string" && rawValue.trim() === "") return emptyResult;
  const v = Number(rawValue);
  if (!Number.isFinite(v)) return emptyResult;
  if (v >= BENCH_BUCK_MIN_V && v <= BENCH_BUCK_MAX_V) {
    return {
      valid: true,
      inRange: true,
      value: v,
      cls: "b-pass",
      text: "Within safe 5.00 V ±0.10 V window",
    };
  }
  return {
    valid: true,
    inRange: false,
    value: v,
    cls: "b-fail",
    text: "Out of range — adjust buck pot before powering ESP32",
  };
}

export function applyProbeOutcome(probeState, outcome, rigProfile) {
  const attempts = (Number(probeState?.attempts) || 0) + 1;
  if (outcome === "down") {
    return {
      status: "pass",
      passed: true,
      needsInvertHint: false,
      guidance: "",
      attempts,
    };
  }
  if (outcome === "up") {
    const guidance =
      rigProfile === "autorig_xl"
        ? "Wrong direction detected — toggle Invert Elevation Direction (elev_dir_invert) on AutoRig XL, then re-run the -2° Probe until it tilts DOWN."
        : "Wrong direction detected — power off and swap one stepper coil pair (or toggle elev_dir_invert), then re-run the -2° Probe until it tilts DOWN.";
    return {
      status: "needs_reprobe",
      passed: false,
      needsInvertHint: true,
      guidance,
      attempts,
    };
  }
  return {
    status: probeState?.status || "pending",
    passed: Boolean(probeState?.passed),
    needsInvertHint: Boolean(probeState?.needsInvertHint),
    guidance: String(probeState?.guidance || ""),
    attempts: Number(probeState?.attempts) || 0,
  };
}

export function canAdvanceFromStep(state, stepIdx) {
  if (!state || typeof state !== "object") return false;
  switch (stepIdx) {
    case 0:
      return isSafetyGateSatisfied(state.safetyGate);
    case 1:
      return evaluateBuckVoltage(state.buckVoltageV).inRange;
    case 2:
      return Boolean(state.gpio14Verified && state.gpio27Verified);
    case 3:
      return state.lcdStatus === "pass" || state.lcdStatus === "skipped_not_installed";
    case 4:
      return state.probe?.status === "pass";
    case 5:
      return Boolean(state.homeConfirmed);
    case 6:
      return state.spinStatus === "pass" || state.spinStatus === "fail";
    default:
      return false;
  }
}

export function buildBenchSignoffPayload(state, now = new Date()) {
  const { iso, dateStr } = isoDateString(now);
  const profile = String(state?.rigProfile || "compact").trim() || "compact";
  const fileProfile = safeFileSlug(profile);
  const buck = evaluateBuckVoltage(state?.buckVoltageV);
  const safetyOk = isSafetyGateSatisfied(state?.safetyGate);
  const gpioOk = Boolean(state?.gpio14Verified && state?.gpio27Verified);
  const lcdStatus = String(state?.lcdStatus || "pending");
  const lcdOk = lcdStatus === "pass" || lcdStatus === "skipped_not_installed";
  const probeStatus = String(state?.probe?.status || "pending");
  const probeOk = probeStatus === "pass";
  const homeOk = Boolean(state?.homeConfirmed);
  const spinStatus = String(state?.spinStatus || "pending");
  const spinOk = spinStatus === "pass";
  const overallPass = Boolean(safetyOk && buck.inRange && gpioOk && lcdOk && probeOk && homeOk && spinOk);

  return {
    filename: `orbitscan-bench-signoff-${fileProfile}-${dateStr}.json`,
    payload: {
      schema_version: 1,
      rig_profile: profile,
      fw_version: String(state?.telemetry?.fw_version || state?.fwVersion || ""),
      hardware_status_note: BENCH_HONESTY_DEFAULT,
      signed_off_at: iso,
      date: dateStr,
      safety_gate: {
        usb_unplugged: Boolean(state?.safetyGate?.usbUnplugged),
        phone_off_arm_clear: Boolean(state?.safetyGate?.phoneOffArmClear),
      },
      steps: {
        step0_safety_gate: {
          passed: safetyOk,
          usb_unplugged: Boolean(state?.safetyGate?.usbUnplugged),
          phone_off_arm_clear: Boolean(state?.safetyGate?.phoneOffArmClear),
        },
        step1_buck_voltage: {
          passed: buck.inRange,
          voltage_v: buck.valid ? buck.value : null,
          min_v: BENCH_BUCK_MIN_V,
          max_v: BENCH_BUCK_MAX_V,
          in_range: buck.inRange,
        },
        step2_gpio_inputs: {
          passed: gpioOk,
          gpio14_verified: Boolean(state?.gpio14Verified),
          gpio27_verified: Boolean(state?.gpio27Verified),
        },
        step3_lcd_1602a: {
          passed: lcdOk,
          status: lcdStatus,
          display_detected: Boolean(state?.telemetry?.display_detected ?? state?.displayDetected),
          display_info: state?.telemetry?.display_info ?? state?.displayInfo ?? null,
        },
        step4_arm_probe: {
          passed: probeOk,
          status: probeStatus,
          attempts: Number(state?.probe?.attempts) || 0,
          elev_dir_invert: Boolean(state?.elevDirInvert ?? state?.telemetry?.elev_dir_invert),
        },
        step5_arm_home: {
          passed: homeOk,
          arm_homed: Boolean(state?.armHomed ?? state?.telemetry?.arm_homed),
          home_confirmed: homeOk,
        },
        step6_turntable_360: {
          passed: spinOk,
          status: spinStatus,
        },
      },
      notes: String(state?.notes || ""),
      overall_pass: overallPass,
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
    if (opts.placeholder !== undefined) node.placeholder = String(opts.placeholder);
    if (opts.checked !== undefined) node.checked = Boolean(opts.checked);
    if (opts.disabled !== undefined) node.disabled = Boolean(opts.disabled);
    if (opts.css) node.style.cssText = opts.css;
    if (opts.dataset && typeof opts.dataset === "object") {
      for (const [k, v] of Object.entries(opts.dataset)) {
        if (v !== undefined && v !== null) node.dataset[k] = String(v);
      }
    }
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

function makeBadge(cls, text, testId = null) {
  return makeEl("span", {
    className: `badge ${cls}`,
    text,
    attrs: testId ? { "data-testid": testId } : null,
  });
}

function cloneState(s) {
  return {
    ...s,
    safetyGate: { ...s.safetyGate },
    probe: { ...s.probe },
    telemetry: { ...s.telemetry },
  };
}

export function statusPillInfo(state) {
  if (state?.localSignoffDate && state?.localSignoffOverallPass !== false) {
    return {
      cls: "b-pass",
      text: `Local Bench Sign-Off Complete (${state.localSignoffDate})`,
    };
  }
  return {
    cls: "b-warn",
    text: BENCH_HONESTY_DEFAULT,
  };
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

export function createBenchWizardController({
  modalEl,
  openModalFn,
  closeModalFn,
  fetcher = (...args) => fetch(...args),
  toastFn = () => {},
  onRigSnapshot = null,
} = {}) {
  let state = createInitialState("compact");
  let pollTimer = null;
  let pollSessionId = 0;
  let nextBtnEl = null;

  function notify(title, body, tone = "info") {
    if (typeof toastFn === "function") toastFn(title, body, tone);
  }

  function setActionMessage(text, tone = "muted") {
    state.lastActionMsg = String(text || "");
    state.lastActionTone = tone;
  }

  function stopPolling() {
    pollSessionId += 1;
    if (pollTimer !== null) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function requestJson(url, options = undefined) {
    try {
      const res = await fetcher(url, options);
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

  function applyTelemetry(data) {
    if (!data || typeof data !== "object") return;
    const prevSeq = Number(state.telemetry.button_trigger_seq) || 0;
    const nextSeq = Number(data.button_trigger_seq) || 0;

    state.telemetry = {
      connected: Boolean(data.connected),
      fw_version: String(data.fw_version || ""),
      rig_profile: String(data.rig_profile || ""),
      arm_homed: Boolean(data.arm_homed),
      home_switch_triggered: Boolean(data.home_switch_triggered),
      button_pressed: Boolean(data.button_pressed),
      button_trigger_seq: nextSeq,
      display_detected: Boolean(data.display_detected),
      display_info: data.display_info ?? null,
      elev_dir_invert: Boolean(data.elev_dir_invert),
    };

    if ("elev_dir_invert" in data) state.elevDirInvert = Boolean(data.elev_dir_invert);
    if ("arm_homed" in data) state.armHomed = Boolean(data.arm_homed);

    if (state.step === 2) {
      if (state.gpio27BaselineSeq === null) {
        state.gpio27BaselineSeq = nextSeq;
      }
      if (data.home_switch_triggered === true) {
        state.gpio14Verified = true;
      }
      if (data.button_pressed === true || nextSeq > state.gpio27BaselineSeq || nextSeq > prevSeq) {
        state.gpio27Verified = true;
      }
    }

    if (typeof onRigSnapshot === "function") {
      try {
        onRigSnapshot(data);
      } catch (_) {
        // Keep wizard resilient to listener errors.
      }
    }
  }

  async function pollStatusOnce(expectedSessionId = pollSessionId) {
    const res = await requestJson("/api/rig/status");
    if (expectedSessionId !== pollSessionId || !state.open) return res;
    if (res.ok) {
      applyTelemetry(res.data);
      render();
    }
    return res;
  }

  function syncPollingForStep() {
    stopPolling();
    if (!state.open || !POLLED_STEPS.has(state.step)) return;
    if (state.step === 2 && state.gpio27BaselineSeq === null) {
      state.gpio27BaselineSeq = Number(state.telemetry.button_trigger_seq) || 0;
    }
    const sid = pollSessionId;
    pollStatusOnce(sid);
    pollTimer = setInterval(() => {
      if (!state.open || !POLLED_STEPS.has(state.step)) {
        stopPolling();
        return;
      }
      pollStatusOnce(sid);
    }, POLL_INTERVAL_MS);
  }

  function goToStep(nextStep) {
    const clamped = Math.max(0, Math.min(BENCH_STEP_TITLES.length - 1, Number(nextStep) || 0));
    if (clamped > state.step && !canAdvanceFromStep(state, state.step)) return;
    if (clamped > 0 && !isSafetyGateSatisfied(state.safetyGate)) return;
    state.step = clamped;
    setActionMessage("", "muted");
    syncPollingForStep();
    render();
  }

  async function triggerEmergencyStop() {
    const res = await requestJson("/api/rig/jog", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ stop: true }),
    });
    if (res.ok) {
      setActionMessage("Emergency Stop sent to rig.", "pass");
      notify("Emergency Stop Sent", "All stepper motion halted.", "ok");
    } else {
      setActionMessage(`Emergency Stop error: ${res.error}`, "fail");
      notify("Emergency Stop Failed", res.error, "error");
    }
    render();
    return res;
  }

  async function runArmProbe() {
    state.busy = true;
    render();
    const res = await requestJson("/api/rig/jog", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ arm_probe_deg: -2.0 }),
    });
    state.busy = false;
    if (res.ok) {
      setActionMessage("Sent -2° elevation probe. Observe arm direction and record Down or Up below.", "warn");
      notify("-2° Probe Sent", "Confirm whether the arm tilted DOWN or UP.", "info");
    } else {
      setActionMessage(`-2° probe failed: ${res.error}`, "fail");
      notify("Probe Failed", res.error, "error");
    }
    render();
    return res;
  }

  async function toggleElevDirInvert() {
    const nextVal = !Boolean(state.elevDirInvert);
    state.busy = true;
    render();
    const res = await requestJson("/api/rig/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ elev_dir_invert: nextVal, confirm_hardware: true }),
    });
    state.busy = false;
    if (res.ok) {
      state.elevDirInvert = Boolean(res.data?.elev_dir_invert ?? nextVal);
      state.telemetry.elev_dir_invert = state.elevDirInvert;
      // Safety interlock: flipping elev_dir_invert ALWAYS invalidates prior probe pass until re-verified
      state.probe.status = "needs_reprobe";
      state.probe.passed = false;
      state.probe.needsInvertHint = false;
      state.probe.guidance = "";
      setActionMessage(
        `elev_dir_invert set to ${state.elevDirInvert ? "true" : "false"}. Re-run the -2° probe to confirm DOWN motion.`,
        "pass"
      );
      notify("Direction Updated", `elev_dir_invert = ${state.elevDirInvert} — re-run -2° probe before homing.`, "ok");
    } else {
      setActionMessage(`Could not update elev_dir_invert: ${res.error}`, "fail");
      notify("Config Update Failed", res.error, "error");
    }
    render();
    return res;
  }

  async function runHomeCommand() {
    state.busy = true;
    render();
    const res = await requestJson("/api/rig/jog", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ home: true, confirm_hardware: true }),
    });
    state.busy = false;
    if (res.ok) {
      state.homeCommandSent = true;
      setActionMessage("3°/s arm homing started. Verify it stops cleanly on GPIO 14 switch.", "warn");
      notify("Homing Started", "Keep hand near Emergency Stop while homing.", "info");
      pollStatusOnce(pollSessionId);
    } else {
      setActionMessage(`Homing failed: ${res.error}`, "fail");
      notify("Homing Failed", res.error, "error");
    }
    render();
    return res;
  }

  async function runSpinTest() {
    state.busy = true;
    render();
    const res = await requestJson("/api/rig/jog", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ delta_deg: 360 }),
    });
    state.busy = false;
    if (res.ok) {
      state.spinCommandSent = true;
      setActionMessage("+360° turntable spin sent. Inspect for binding, slip, or cable snag, then record Pass/Fail.", "warn");
      notify("360° Spin Sent", "Confirm smooth full rotation and return.", "info");
    } else {
      setActionMessage(`360° spin failed: ${res.error}`, "fail");
      notify("Spin Test Failed", res.error, "error");
    }
    render();
    return res;
  }

  async function sendLcdTestPattern() {
    state.busy = true;
    render();
    const res = await requestJson("/api/rig/display", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        line1: "OrbitScan Bench",
        line2: "LCD Pattern OK",
        backlight: true,
        ttl_s: 8.0,
      }),
    });
    state.busy = false;
    if (res.ok) {
      state.lcdTestSent = true;
      if (typeof res.data?.display_detected === "boolean") {
        state.telemetry.display_detected = res.data.display_detected;
      }
      setActionMessage("Sent 1602A LCD test pattern (8 s TTL).", "pass");
      notify("LCD Test Sent", "Verify text readability on the 1602A display.", "ok");
    } else {
      setActionMessage(`LCD test failed: ${res.error}`, "fail");
      notify("LCD Test Failed", res.error, "error");
    }
    render();
    return res;
  }

  function completeLocalSignoff() {
    const artifact = buildBenchSignoffPayload(state);
    if (artifact.payload.overall_pass !== true) {
      setActionMessage(
        "Cannot record passing sign-off while one or more checks failed. You can still export the JSON report to archive this run.",
        "warn"
      );
      notify("Sign-Off Blocked", "All required checks must pass before recording local sign-off.", "warn");
      render();
      return artifact;
    }
    const dateStr = artifact.payload.date;
    state.localSignoffDate = dateStr;
    state.localSignoffOverallPass = true;
    writeLocalSignoff(state.rigProfile, dateStr, true);
    setActionMessage(
      `Local bench sign-off saved (${dateStr}). Repo-wide hardware status claim remains unchanged.`,
      "pass"
    );
    notify("Local Sign-Off Saved", `Recorded locally for ${dateStr}. Export JSON to archive.`, "ok");
    render();
    return artifact;
  }

  function exportSignoff() {
    const artifact = buildBenchSignoffPayload(state);
    triggerJsonDownload(artifact.filename, artifact.payload);
    notify("Bench Sign-Off Exported", artifact.filename, "ok");
    return artifact;
  }

  function renderTelemetryRow() {
    const t = state.telemetry;
    return makeEl(
      "div",
      {
        css: "display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:8px 10px;border-radius:10px;border:1px solid var(--border);background:rgba(15,23,42,0.55);font-size:12px;",
      },
      makeBadge(t.connected ? "b-pass" : "b-muted", t.connected ? "Rig Connected" : "Rig Offline"),
      makeBadge("b-muted", `FW: ${t.fw_version || "—"}`),
      makeBadge("b-muted", `Profile: ${t.rig_profile || state.rigProfile}`),
      makeBadge(t.arm_homed ? "b-pass" : "b-warn", t.arm_homed ? "Arm Homed" : "Not Homed"),
      makeBadge(t.home_switch_triggered ? "b-pass" : "b-muted", `GPIO14: ${t.home_switch_triggered ? "ACTIVE" : "OPEN"}`),
      makeBadge(t.button_pressed ? "b-pass" : "b-muted", `GPIO27: ${t.button_pressed ? "PRESSED" : "IDLE"} (seq ${t.button_trigger_seq})`),
      makeBadge(t.elev_dir_invert ? "b-warn" : "b-muted", `elev_dir_invert: ${t.elev_dir_invert ? "true" : "false"}`)
    );
  }

  function renderHeader() {
    const pill = statusPillInfo(state);
    const compactBtn = makeEl("button", {
      type: "button",
      className: `sm ${state.rigProfile === "compact" ? "primary" : "ghost"}`,
      text: "AutoRig Compact (202 mm)",
      dataset: { profile: "compact" },
      attrs: {
        "aria-pressed": state.rigProfile === "compact" ? "true" : "false",
        "data-testid": "bench-profile-compact",
      },
      on: {
        click: () => {
          state.rigProfile = "compact";
          state.localSignoffDate = readLocalSignoff("compact");
          render();
        },
      },
    });
    const xlBtn = makeEl("button", {
      type: "button",
      className: `sm ${state.rigProfile === "autorig_xl" ? "primary" : "ghost"}`,
      text: "AutoRig XL (450 mm)",
      dataset: { profile: "autorig_xl" },
      attrs: {
        "aria-pressed": state.rigProfile === "autorig_xl" ? "true" : "false",
        "data-testid": "bench-profile-xl",
      },
      on: {
        click: () => {
          state.rigProfile = "autorig_xl";
          state.localSignoffDate = readLocalSignoff("autorig_xl");
          render();
        },
      },
    });

    const closeBtn = makeEl("button", {
      type: "button",
      className: "sm ghost",
      text: "Close",
      attrs: { "aria-label": "Close bench commissioning wizard" },
      on: { click: () => close() },
    });

    return makeEl(
      "div",
      { className: "modal-head", css: "flex-wrap:wrap;gap:10px;" },
      makeEl(
        "div",
        { css: "display:flex;flex-direction:column;gap:6px;min-width:0;flex:1 1 auto;" },
        makeEl(
          "div",
          { css: "display:flex;align-items:center;gap:10px;flex-wrap:wrap;" },
          makeEl("h3", {
            text: "Motorized Rig Bench Commissioning",
            css: "margin:0;font-size:16px;font-weight:800;",
          }),
          makeBadge(pill.cls, pill.text, "bench-honesty-pill")
        ),
        makeEl(
          "div",
          {
            css: "display:inline-flex;gap:6px;flex-wrap:wrap;",
            attrs: { role: "group", "aria-label": "Select rig profile" },
          },
          compactBtn,
          xlBtn
        )
      ),
      closeBtn
    );
  }

  function renderStepper() {
    const items = BENCH_STEP_TITLES.map((title, idx) => {
      const isActive = idx === state.step;
      const done = canAdvanceFromStep(state, idx) && idx < state.step;
      const cls = isActive ? "primary" : done ? "b-pass" : "ghost";
      const reachable = idx === 0 || (isSafetyGateSatisfied(state.safetyGate) && idx <= state.step);
      return makeEl("button", {
        type: "button",
        className: `sm ${cls}`,
        text: `${idx}`,
        disabled: !reachable,
        attrs: {
          title,
          "aria-label": title,
          "aria-current": isActive ? "step" : undefined,
        },
        css: "min-width:34px;padding:4px 8px;",
        on: { click: () => goToStep(idx) },
      });
    });

    return makeEl(
      "div",
      {
        css: "display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:10px 18px;border-bottom:1px solid var(--border);background:rgba(15,23,42,0.45);",
      },
      makeEl("div", {
        text: `${BENCH_STEP_TITLES[state.step]} (${state.step + 1} / ${BENCH_STEP_TITLES.length})`,
        css: "font-weight:700;font-size:13px;color:var(--text);",
      }),
      makeEl("div", { css: "display:flex;gap:6px;flex-wrap:wrap;", attrs: { role: "navigation", "aria-label": "Commissioning steps" } }, items)
    );
  }

  function renderStep0() {
    const gateOk = isSafetyGateSatisfied(state.safetyGate);

    const chkUsb = makeEl("input", {
      id: "benchChkUsbUnplugged",
      type: "checkbox",
      checked: state.safetyGate.usbUnplugged,
      attrs: { "data-testid": "bench-chk-usb" },
      on: {
        change: (ev) => {
          state.safetyGate.usbUnplugged = Boolean(ev?.target?.checked ?? !state.safetyGate.usbUnplugged);
          render();
        },
      },
    });
    const chkPhone = makeEl("input", {
      id: "benchChkPhoneClear",
      type: "checkbox",
      checked: state.safetyGate.phoneOffArmClear,
      attrs: { "data-testid": "bench-chk-phone" },
      on: {
        change: (ev) => {
          state.safetyGate.phoneOffArmClear = Boolean(ev?.target?.checked ?? !state.safetyGate.phoneOffArmClear);
          render();
        },
      },
    });

    const beginBtn = makeEl("button", {
      id: "benchBtnBegin",
      type: "button",
      className: "primary",
      text: "Confirm Safety & Begin →",
      disabled: !gateOk,
      attrs: { "data-testid": "bench-begin-btn" },
      css: "min-height:44px;font-weight:700;",
      on: { click: () => goToStep(1) },
    });

    return makeEl(
      "div",
      {
        attrs: { "data-testid": "bench-step-0" },
        css: "border:2px solid rgba(245,158,11,0.75);border-radius:14px;padding:18px;background:linear-gradient(135deg,rgba(239,68,68,0.14),rgba(245,158,11,0.10));display:flex;flex-direction:column;gap:14px;",
      },
      makeEl(
        "div",
        { css: "display:flex;align-items:center;gap:10px;flex-wrap:wrap;" },
        makeBadge("b-fail", "REQUIRED SAFETY GATE"),
        makeEl("div", {
          text: "Complete both physical checks before powering or moving the rig.",
          css: "font-weight:700;font-size:14px;",
        })
      ),
      makeEl(
        "label",
        {
          css: "display:flex;align-items:flex-start;gap:10px;padding:10px 12px;border-radius:10px;border:1px solid rgba(245,158,11,0.35);background:rgba(15,23,42,0.55);cursor:pointer;",
        },
        chkUsb,
        makeEl("span", {
          text: "USB cable is unplugged from the ESP32 before probing or adjusting the 5 V buck converter.",
          css: "font-size:13px;line-height:1.4;",
        })
      ),
      makeEl(
        "label",
        {
          css: "display:flex;align-items:flex-start;gap:10px;padding:10px 12px;border-radius:10px;border:1px solid rgba(245,158,11,0.35);background:rgba(15,23,42,0.55);cursor:pointer;",
        },
        chkPhone,
        makeEl("span", {
          text: "Phone is removed from the mount and the entire arm swing zone is clear of hands, cables, and tools.",
          css: "font-size:13px;line-height:1.4;",
        })
      ),
      makeEl(
        "div",
        { css: "display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;" },
        makeBadge(gateOk ? "b-pass" : "b-warn", gateOk ? "Safety gate satisfied" : "Check both boxes to unlock Step 1"),
        beginBtn
      )
    );
  }

  function renderStep1() {
    const ev = evaluateBuckVoltage(state.buckVoltageV);
    const badgeEl = makeBadge(ev.cls, ev.text, "bench-buck-badge");
    const input = makeEl("input", {
      id: "benchBuckVoltageInput",
      type: "number",
      value: state.buckVoltageV,
      placeholder: "e.g. 5.00",
      attrs: {
        step: "0.01",
        min: "0",
        max: "24",
        inputmode: "decimal",
        "aria-label": "Measured buck converter voltage in volts",
        "data-testid": "bench-buck-input",
      },
      css: "max-width:180px;padding:10px 12px;border-radius:8px;border:1px solid var(--border-hi);background:#0b1220;color:var(--text);font-size:15px;",
      on: {
        input: (e) => {
          state.buckVoltageV = String(e?.target?.value ?? "");
          const nextEv = evaluateBuckVoltage(state.buckVoltageV);
          badgeEl.className = `badge ${nextEv.cls}`;
          badgeEl.textContent = nextEv.text;
          if (nextBtnEl) nextBtnEl.disabled = !nextEv.inRange;
        },
      },
    });

    return makeEl(
      "div",
      { css: "display:flex;flex-direction:column;gap:12px;" },
      makeEl("p", {
        text: "With the ESP32 unplugged, measure the buck converter output with a multimeter and trim the potentiometer to 5.00 V (safe window: 4.90 V – 5.10 V).",
        css: "margin:0;font-size:13px;color:var(--muted);",
      }),
      makeEl(
        "div",
        { css: "display:flex;align-items:center;gap:12px;flex-wrap:wrap;" },
        makeEl("label", { text: "Measured Output (V):", attrs: { for: "benchBuckVoltageInput" }, css: "font-weight:600;font-size:13px;" }),
        input,
        badgeEl
      )
    );
  }

  function renderStep2() {
    const chk14 = makeEl("input", {
      type: "checkbox",
      checked: state.gpio14Verified,
      attrs: { "data-testid": "bench-gpio14-chk" },
      on: {
        change: (e) => {
          state.gpio14Verified = Boolean(e?.target?.checked ?? !state.gpio14Verified);
          render();
        },
      },
    });
    const chk27 = makeEl("input", {
      type: "checkbox",
      checked: state.gpio27Verified,
      attrs: { "data-testid": "bench-gpio27-chk" },
      on: {
        change: (e) => {
          state.gpio27Verified = Boolean(e?.target?.checked ?? !state.gpio27Verified);
          render();
        },
      },
    });

    return makeEl(
      "div",
      { css: "display:flex;flex-direction:column;gap:12px;" },
      makeEl("p", {
        text: "Live polling GET /api/rig/status while this step is open. Actuate the GPIO 14 arm home switch and press the GPIO 27 trigger button to verify both inputs.",
        css: "margin:0;font-size:13px;color:var(--muted);",
      }),
      renderTelemetryRow(),
      makeEl(
        "div",
        { css: "display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px;" },
        makeEl(
          "label",
          {
            css: "display:flex;align-items:center;gap:10px;padding:12px;border-radius:10px;border:1px solid var(--border);background:rgba(15,23,42,0.55);cursor:pointer;",
          },
          chk14,
          makeEl("span", { text: "GPIO 14 Home Switch verified (home_switch_triggered)" }),
          makeBadge(state.gpio14Verified ? "b-pass" : "b-muted", state.gpio14Verified ? "VERIFIED" : "WAITING")
        ),
        makeEl(
          "label",
          {
            css: "display:flex;align-items:center;gap:10px;padding:12px;border-radius:10px;border:1px solid var(--border);background:rgba(15,23,42,0.55);cursor:pointer;",
          },
          chk27,
          makeEl("span", { text: "GPIO 27 Trigger Button verified (button_pressed / seq)" }),
          makeBadge(state.gpio27Verified ? "b-pass" : "b-muted", state.gpio27Verified ? "VERIFIED" : "WAITING")
        )
      )
    );
  }

  function renderStep3() {
    const det = state.telemetry.display_detected;
    const info = state.telemetry.display_info;
    const infoText = info ? (typeof info === "string" ? info : JSON.stringify(info)) : "none reported";

    return makeEl(
      "div",
      { css: "display:flex;flex-direction:column;gap:12px;" },
      makeEl("p", {
        text: "Send a temporary test pattern to the optional 1602A I2C LCD, or skip cleanly if your build omits the display.",
        css: "margin:0;font-size:13px;color:var(--muted);",
      }),
      renderTelemetryRow(),
      makeEl(
        "div",
        { css: "display:flex;align-items:center;gap:10px;flex-wrap:wrap;" },
        makeBadge(det ? "b-pass" : "b-muted", det ? "1602A Detected" : "LCD Not Detected"),
        makeEl("span", { text: `Info: ${infoText}`, css: "font-size:12px;color:var(--muted);" }),
        makeEl("button", {
          type: "button",
          className: "primary sm",
          text: "Send LCD Test Pattern",
          disabled: state.busy,
          attrs: { "data-testid": "bench-lcd-test-btn" },
          on: { click: () => sendLcdTestPattern() },
        })
      ),
      makeEl(
        "div",
        { css: "display:flex;gap:8px;flex-wrap:wrap;" },
        makeEl("button", {
          type: "button",
          className: `sm ${state.lcdStatus === "pass" ? "primary" : "ghost"}`,
          text: "Pass — Pattern Readable",
          on: {
            click: () => {
              state.lcdStatus = "pass";
              render();
            },
          },
        }),
        makeEl("button", {
          type: "button",
          className: `sm ${state.lcdStatus === "skipped_not_installed" ? "primary" : "ghost"}`,
          text: "Skip — LCD Not Installed",
          on: {
            click: () => {
              state.lcdStatus = "skipped_not_installed";
              render();
            },
          },
        }),
        makeEl("button", {
          type: "button",
          className: `sm ${state.lcdStatus === "fail" ? "danger" : "ghost"}`,
          text: "Fail — Contrast / Wiring Issue",
          on: {
            click: () => {
              state.lcdStatus = "fail";
              render();
            },
          },
        }),
        makeBadge(
          state.lcdStatus === "pass" || state.lcdStatus === "skipped_not_installed"
            ? "b-pass"
            : state.lcdStatus === "fail"
              ? "b-fail"
              : "b-muted",
          `Status: ${state.lcdStatus}`
        )
      )
    );
  }

  function renderStep4() {
    const p = state.probe;
    const showInvertBtn = state.rigProfile === "autorig_xl" || p.needsInvertHint;
    const probeBadgeCls = p.status === "pass" ? "b-pass" : p.status === "needs_reprobe" ? "b-fail" : "b-muted";
    const probeBadgeTxt =
      p.status === "pass"
        ? `PASS (${p.attempts} attempt${p.attempts === 1 ? "" : "s"})`
        : p.status === "needs_reprobe"
          ? "RE-PROBE REQUIRED"
          : "NOT TESTED";

    return makeEl(
      "div",
      { css: "display:flex;flex-direction:column;gap:12px;" },
      makeEl(
        "div",
        {
          css: "padding:10px 12px;border-radius:10px;border:1px solid rgba(239,68,68,0.4);background:rgba(239,68,68,0.1);font-size:12.5px;",
        },
        "Motion Step — Keep hand ready on EMERGENCY STOP. Verify the arm tilts DOWN on a -2° probe before homing."
      ),
      renderTelemetryRow(),
      makeEl(
        "div",
        { css: "display:flex;align-items:center;gap:10px;flex-wrap:wrap;" },
        makeEl("button", {
          type: "button",
          className: "primary",
          text: "Run -2° Probe",
          disabled: state.busy,
          attrs: { "data-testid": "bench-probe-btn" },
          css: "min-height:40px;",
          on: { click: () => runArmProbe() },
        }),
        makeBadge(probeBadgeCls, probeBadgeTxt, "bench-probe-badge"),
        showInvertBtn
          ? makeEl("button", {
              type: "button",
              className: "sm ghost",
              text: `Toggle Invert Elevation Direction (currently ${state.elevDirInvert ? "ON" : "OFF"})`,
              disabled: state.busy,
              attrs: { "data-testid": "bench-invert-elev-btn" },
              on: { click: () => toggleElevDirInvert() },
            })
          : null
      ),
      makeEl(
        "div",
        { css: "display:flex;gap:8px;flex-wrap:wrap;" },
        makeEl("button", {
          type: "button",
          className: "sm ghost",
          text: "Observed: Tilted DOWN (Correct)",
          attrs: { "data-testid": "bench-probe-down-btn" },
          on: {
            click: () => {
              state.probe = applyProbeOutcome(state.probe, "down", state.rigProfile);
              render();
            },
          },
        }),
        makeEl("button", {
          type: "button",
          className: "sm danger",
          text: "Observed: Tilted UP (Wrong Direction)",
          attrs: { "data-testid": "bench-probe-up-btn" },
          on: {
            click: () => {
              state.probe = applyProbeOutcome(state.probe, "up", state.rigProfile);
              render();
            },
          },
        })
      ),
      p.guidance
        ? makeEl("div", {
            text: p.guidance,
            attrs: { role: "alert", "data-testid": "bench-probe-guidance" },
            css: "padding:10px 12px;border-radius:10px;border:1px solid rgba(245,158,11,0.6);background:rgba(245,158,11,0.14);font-size:12.5px;color:#fde68a;",
          })
        : null
    );
  }

  function renderStep5() {
    const confirmChk = makeEl("input", {
      type: "checkbox",
      checked: state.homeConfirmed,
      attrs: { "data-testid": "bench-home-confirm-chk" },
      on: {
        change: (e) => {
          state.homeConfirmed = Boolean(e?.target?.checked ?? !state.homeConfirmed);
          render();
        },
      },
    });

    return makeEl(
      "div",
      { css: "display:flex;flex-direction:column;gap:12px;" },
      makeEl(
        "div",
        {
          css: "padding:10px 12px;border-radius:10px;border:1px solid rgba(239,68,68,0.4);background:rgba(239,68,68,0.1);font-size:12.5px;",
        },
        "Motion Step — Runs slow 3°/s arm homing with confirm_hardware=true. Stop immediately if the arm moves past the switch."
      ),
      renderTelemetryRow(),
      makeEl(
        "div",
        { css: "display:flex;align-items:center;gap:10px;flex-wrap:wrap;" },
        makeEl("button", {
          type: "button",
          className: "primary",
          text: "Start 3°/s Arm Homing",
          disabled: state.busy,
          attrs: { "data-testid": "bench-home-btn" },
          css: "min-height:40px;",
          on: { click: () => runHomeCommand() },
        }),
        makeBadge(state.armHomed ? "b-pass" : "b-warn", state.armHomed ? "arm_homed: true" : "arm_homed: false")
      ),
      makeEl(
        "label",
        {
          css: "display:flex;align-items:center;gap:10px;padding:12px;border-radius:10px;border:1px solid var(--border);background:rgba(15,23,42,0.55);cursor:pointer;",
        },
        confirmChk,
        makeEl("span", {
          text: "Confirm arm stopped cleanly against the GPIO 14 home switch with zero chatter or slip.",
          css: "font-size:13px;",
        })
      )
    );
  }

  function renderStep6() {
    const notesArea = makeEl("textarea", {
      value: state.notes,
      placeholder: "Optional bench notes (motor temp, gear backlash, belt tension, LCD readability, issues observed)...",
      attrs: {
        rows: "3",
        "aria-label": "Bench commissioning notes",
        "data-testid": "bench-notes-input",
      },
      css: "width:100%;padding:10px;border-radius:8px;border:1px solid var(--border-hi);background:#0b1220;color:var(--text);font-size:12.5px;resize:vertical;",
      on: {
        input: (e) => {
          state.notes = String(e?.target?.value ?? "");
        },
      },
    });

    const summary = buildBenchSignoffPayload(state).payload.steps;
    const summaryBadges = Object.entries(summary).map(([key, val]) =>
      makeBadge(val.passed ? "b-pass" : "b-fail", `${key}: ${val.passed ? "PASS" : "FAIL"}`)
    );

    return makeEl(
      "div",
      { css: "display:flex;flex-direction:column;gap:12px;" },
      makeEl("p", {
        text: "Run a +360° turntable spin check, record Pass or Fail, add optional bench notes, then save your local sign-off and export the JSON record.",
        css: "margin:0;font-size:13px;color:var(--muted);",
      }),
      makeEl(
        "div",
        { css: "display:flex;align-items:center;gap:10px;flex-wrap:wrap;" },
        makeEl("button", {
          type: "button",
          className: "primary",
          text: "Run +360° Spin",
          disabled: state.busy,
          attrs: { "data-testid": "bench-spin-btn" },
          css: "min-height:40px;",
          on: { click: () => runSpinTest() },
        }),
        makeEl("button", {
          type: "button",
          className: `sm ${state.spinStatus === "pass" ? "primary" : "ghost"}`,
          text: "Pass — Smooth 360° Return",
          attrs: { "data-testid": "bench-spin-pass-btn" },
          on: {
            click: () => {
              state.spinStatus = "pass";
              render();
            },
          },
        }),
        makeEl("button", {
          type: "button",
          className: `sm ${state.spinStatus === "fail" ? "danger" : "ghost"}`,
          text: "Fail — Binding / Slip / Snag",
          attrs: { "data-testid": "bench-spin-fail-btn" },
          on: {
            click: () => {
              state.spinStatus = "fail";
              render();
            },
          },
        })
      ),
      makeEl("div", { css: "display:flex;gap:6px;flex-wrap:wrap;" }, summaryBadges),
      notesArea,
      makeEl(
        "div",
        { css: "display:flex;align-items:center;gap:10px;flex-wrap:wrap;justify-content:space-between;" },
        makeEl("span", {
          text: "Local sign-off stays in this browser and exported JSON; repo-wide hardware status claims remain unchanged.",
          css: "font-size:11.5px;color:var(--muted);",
        }),
        makeEl("button", {
          type: "button",
          className: "primary",
          text: "Record Local Sign-Off",
          disabled: !buildBenchSignoffPayload(state).payload.overall_pass,
          attrs: { "data-testid": "bench-signoff-btn" },
          css: "min-height:40px;",
          on: { click: () => completeLocalSignoff() },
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
      case 3:
        return renderStep3();
      case 4:
        return renderStep4();
      case 5:
        return renderStep5();
      case 6:
        return renderStep6();
      default:
        return renderStep0();
    }
  }

  function renderFooter() {
    const showEstop = MOTION_STEPS.has(state.step);
    const estopBtn = showEstop
      ? makeEl("button", {
          type: "button",
          className: "danger",
          text: "■ EMERGENCY STOP",
          attrs: { "data-testid": "bench-estop-btn", "aria-label": "Emergency Stop all rig motion" },
          css: "min-height:44px;font-weight:800;letter-spacing:0.03em;",
          on: { click: () => triggerEmergencyStop() },
        })
      : null;

    const backBtn = makeEl("button", {
      type: "button",
      className: "sm ghost",
      text: "← Back",
      disabled: state.step === 0,
      attrs: { "data-testid": "bench-back-btn" },
      on: { click: () => goToStep(state.step - 1) },
    });

    const nextBtn =
      state.step < BENCH_STEP_TITLES.length - 1
        ? makeEl("button", {
            type: "button",
            className: "sm primary",
            text: "Next →",
            disabled: !canAdvanceFromStep(state, state.step),
            attrs: { "data-testid": "bench-next-btn" },
            on: { click: () => goToStep(state.step + 1) },
          })
        : null;
    nextBtnEl = nextBtn;

    const exportBtn = makeEl("button", {
      type: "button",
      className: "sm ghost",
      text: "⬇ Export Bench Sign-Off (.json)",
      attrs: { "data-testid": "bench-export-btn" },
      on: { click: () => exportSignoff() },
    });

    return makeEl(
      "div",
      {
        id: "benchSafetyBar",
        css: "display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:12px 18px;border-top:1px solid var(--border);background:#0e1625;",
      },
      makeEl("div", { css: "display:flex;align-items:center;gap:10px;flex-wrap:wrap;" }, estopBtn, exportBtn),
      makeEl("div", { css: "display:flex;align-items:center;gap:8px;flex-wrap:wrap;" }, backBtn, nextBtn)
    );
  }

  function render() {
    if (!modalEl) return;
    const actionBanner = state.lastActionMsg
      ? makeEl("div", {
          text: state.lastActionMsg,
          attrs: { role: "status", "aria-live": "polite" },
          css: "margin-top:12px;padding:8px 12px;border-radius:8px;border:1px solid var(--border);background:rgba(15,23,42,0.7);font-size:12px;",
          className: state.lastActionTone === "fail" ? "b-fail" : state.lastActionTone === "pass" ? "b-pass" : state.lastActionTone === "warn" ? "b-warn" : "",
        })
      : null;

    const card = makeEl(
      "div",
      {
        className: "modal-card",
        css: "width:min(820px,94vw);max-height:90vh;",
        attrs: { role: "dialog", "aria-modal": "true", "aria-label": "Motorized Rig Bench Commissioning" },
      },
      renderHeader(),
      renderStepper(),
      makeEl(
        "div",
        {
          className: "modal-body",
          css: "display:flex;flex-direction:column;align-items:stretch;justify-content:flex-start;gap:4px;",
        },
        renderCurrentStep(),
        actionBanner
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

  function open(initialProfile) {
    const profile = normalizeProfile(initialProfile || state.rigProfile);
    state = createInitialState(profile);
    state.open = true;
    state.localSignoffDate = readLocalSignoff(profile);
    render();
    if (typeof openModalFn === "function") {
      openModalFn(modalEl, () => close());
    }
    syncPollingForStep();
    return cloneState(state);
  }

  function close() {
    state.open = false;
    stopPolling();
    if (typeof closeModalFn === "function") {
      closeModalFn(modalEl);
    }
  }

  return {
    open,
    close,
    getState: () => cloneState(state),
    triggerEmergencyStop,
    exportSignoff,
  };
}
