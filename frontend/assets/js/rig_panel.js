// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Rig panel helpers, stitch summaries, USB transport status metadata, and
 * Paired Devices management including the per-device `allow_cad_exec` capability toggle.
 * Strictly zero innerHTML for untrusted/API strings.
 */

import { escHtml, showToast } from "./dom.js";

export const STITCH_METHOD_LABELS = {
  screened_poisson_blend: "Seamless 360° Blend",
  manifold3d_boolean_union: "Exact Union",
  concat_repaired: "Merged and repaired",
};

const isNum = (v) => v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v));

export function stitchSummary(st) {
  const parts = [`Stitched · ${STITCH_METHOD_LABELS[st.merge_method] || "Merged"}`];
  if (isNum(st.icp_rms_mm)) parts.push(`ICP RMS ±${st.icp_rms_mm} mm`);
  if (isNum(st.p90_error_mm)) parts.push(`p90 ${st.p90_error_mm} mm`);
  if (st.fit_quality) parts.push(`fit ${st.fit_quality}`);
  if (isNum(st.scale_factor) && Math.abs(Number(st.scale_factor) - 1) >= 0.002) {
    parts.push(`Scale ${Number(st.scale_factor).toFixed(3)}×`);
  }
  const strays = Number(st.stray_components_removed) || 0;
  if (strays > 0) parts.push(`${strays} stray piece${strays === 1 ? "" : "s"} removed`);
  const d = st.dimensions_mm;
  if (d && isNum(d.x) && isNum(d.y) && isNum(d.z)) parts.push(`${d.x}×${d.y}×${d.z} mm`);
  parts.push(st.is_watertight ? "Watertight" : "Open");
  const warnings = st.fit_warning && Array.isArray(st.warnings) ? st.warnings.filter(Boolean) : [];
  const warning = st.fit_warning
    ? `⚠ ${warnings.length ? warnings.join(" ") : "The halves may not line up well. Check the model before printing."}`
    : "";
  return { text: parts.join(" · "), warning };
}

export function getUsbStatusMeta(info) {
  if (info?.usb_ip) {
    return {
      badgeCls: "badge b-pass",
      badgeText: "USB-C Detected ✓",
      waiting: false,
      tipHtml: `<b>USB-C Direct Active (${escHtml(info.usb_ip)}):</b> Zero-router tethered link ready. Scan QR or open this URL in iOS Safari.`,
    };
  }
  if (info?.usb_device_connected) {
    return {
      badgeCls: "badge b-warn",
      badgeText: "Plugged in — tap Trust (or Hotspot)",
      waiting: true,
      tipHtml: `<b>iPhone detected over USB-C — waiting for link-local address:</b><br>Just plug in USB-C + tap <b>Trust</b> on your iPhone (Personal Hotspot optional), then tap <b>↻</b>.`,
    };
  }
  return {
    badgeCls: "badge b-muted",
    badgeText: "No USB-C",
    waiting: true,
    tipHtml: `<b>USB-C Direct Setup (Zero Wi-Fi):</b><br>Just plug in USB-C + tap <b>Trust</b> on your iPhone (Personal Hotspot optional).`,
  };
}

/** Build the exact PATCH payload for `/api/pairing/devices/{device_id}/capabilities`. */
export function buildCapabilitiesPatch(allowCadExec) {
  return { allow_cad_exec: Boolean(allowCadExec) };
}

/**
 * Send `PATCH /api/pairing/devices/{device_id}/capabilities` with `{"allow_cad_exec": true|false}`.
 * Handles 401/403/network errors calmly without throwing.
 */
export async function togglePairedDeviceCapability({
  deviceId,
  allowCadExec,
  fetcher = (...args) => fetch(...args),
}) {
  const id = String(deviceId || "").trim();
  if (!id) return { ok: false, status: 400, error: "Missing device_id" };
  try {
    const res = await fetcher(`/api/pairing/devices/${encodeURIComponent(id)}/capabilities`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(buildCapabilitiesPatch(allowCadExec)),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText || `HTTP ${res.status}` }));
      const msg =
        res.status === 401 || res.status === 403
          ? "Master sign-in required to change paired-device capabilities."
          : String(err?.detail || res.statusText || `HTTP ${res.status}`);
      return { ok: false, status: res.status, error: msg };
    }
    const data = await res.json().catch(() => ({}));
    return {
      ok: true,
      status: res.status,
      allow_cad_exec: Boolean(data?.capabilities?.allow_cad_exec ?? allowCadExec),
      data,
    };
  } catch (err) {
    return { ok: false, status: 0, error: String(err?.message || "Network error updating device capability.") };
  }
}

/**
 * Render Paired Devices list strictly with createElement + textContent.
 * Each device gets an accessible `Allow CAD runs` checkbox wired to
 * `PATCH /api/pairing/devices/{device_id}/capabilities`, reverting on 401/403/error.
 */
export function renderPairedDevicesList(
  container,
  devices,
  {
    fetcher = (...args) => fetch(...args),
    toastFn = showToast,
    onRevoked = null,
    onCapabilityChanged = null,
  } = {}
) {
  if (!container) return;
  const list = Array.isArray(devices) ? devices : [];
  if (!list.length) {
    const empty = document.createElement("div");
    empty.className = "paired-devices-empty";
    empty.style.cssText = "font-size:11.5px;color:var(--muted);";
    empty.textContent = "No paired devices yet. Scan the 1-scan QR code from your iPhone to pair.";
    container.replaceChildren(empty);
    return;
  }

  const rows = list.map((dev) => {
    const deviceId = String(dev?.device_id || "");
    const deviceName = String(dev?.device_name || "Paired iPhone");
    const createdAt = typeof dev?.created_at === "string" ? dev.created_at : "";
    const allowCad = dev?.allow_cad_exec !== false;

    const row = document.createElement("div");
    row.className = "paired-device-row";
    row.dataset.deviceId = deviceId;

    const meta = document.createElement("div");
    meta.className = "paired-device-meta";
    const nameEl = document.createElement("div");
    nameEl.className = "paired-device-name";
    nameEl.textContent = deviceName;
    meta.appendChild(nameEl);

    if (createdAt) {
      const subEl = document.createElement("div");
      subEl.className = "paired-device-sub";
      subEl.textContent = `Paired ${createdAt}`;
      meta.appendChild(subEl);
    }

    const controls = document.createElement("div");
    controls.className = "paired-device-controls";

    const label = document.createElement("label");
    label.className = "check-pill paired-cad-exec-toggle";
    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.className = "paired-cad-exec-checkbox";
    chk.checked = allowCad;
    chk.setAttribute("role", "switch");
    chk.setAttribute("aria-checked", allowCad ? "true" : "false");
    chk.setAttribute("aria-label", `Allow CAD runs for ${deviceName}`);
    const lblText = document.createElement("span");
    lblText.textContent = "Allow CAD runs";
    label.appendChild(chk);
    label.appendChild(lblText);

    chk.addEventListener("change", async () => {
      const nextVal = Boolean(chk.checked);
      const prevVal = !nextVal;
      chk.disabled = true;
      const result = await togglePairedDeviceCapability({ deviceId, allowCadExec: nextVal, fetcher });
      chk.disabled = false;
      if (!result.ok) {
        chk.checked = prevVal;
        chk.setAttribute("aria-checked", prevVal ? "true" : "false");
        toastFn("Could not update device", result.error || "Permission denied.", "warn");
        return;
      }
      chk.checked = result.allow_cad_exec;
      chk.setAttribute("aria-checked", result.allow_cad_exec ? "true" : "false");
      toastFn(
        "Device updated",
        `${deviceName}: Allow CAD runs ${result.allow_cad_exec ? "enabled" : "disabled"}.`,
        "ok"
      );
      if (typeof onCapabilityChanged === "function") onCapabilityChanged(deviceId, result.allow_cad_exec);
    });

    const revokeBtn = document.createElement("button");
    revokeBtn.type = "button";
    revokeBtn.className = "sm ghost paired-device-revoke";
    revokeBtn.textContent = "Revoke";
    revokeBtn.setAttribute("aria-label", `Revoke ${deviceName}`);
    revokeBtn.addEventListener("click", async () => {
      revokeBtn.disabled = true;
      try {
        const res = await fetcher(`/api/auth/devices/${encodeURIComponent(deviceId)}`, { method: "DELETE" });
        if (!res.ok) {
          const msg =
            res.status === 401 || res.status === 403
              ? "Master sign-in required to revoke a paired device."
              : `HTTP ${res.status}`;
          toastFn("Could not revoke device", msg, "warn");
          revokeBtn.disabled = false;
          return;
        }
        toastFn("Device revoked", `${deviceName} was signed out.`, "ok");
        if (typeof onRevoked === "function") onRevoked(deviceId);
        else row.remove();
      } catch (err) {
        toastFn("Could not revoke device", String(err?.message || "Network error"), "error");
        revokeBtn.disabled = false;
      }
    });

    controls.appendChild(label);
    controls.appendChild(revokeBtn);
    row.appendChild(meta);
    row.appendChild(controls);
    return row;
  });

  container.replaceChildren(...rows);
}

export const CAPTURE_PROFILES = Object.freeze([
  "standard_rear_1x",
  "front_truedepth_ir",
  "two_pass_lidar_macro",
  "photometric_4led",
]);

export const SURFACE_MODES = Object.freeze(["standard", "smooth_plastic"]);

export const AMBIENT_DIM_PROMPT = "Dim ambient room light for best 4-LED shading";

export const SMOOTH_PART_GUIDANCE_TEXT =
  "Smooth / single-color part before Shot #1: add 3–5 small matte alignment stickers or light dry-shampoo mist to break uniform reflections, or choose Photometric 4-LED / Front TrueDepth IR above.";

/**
 * Pure UI state resolver for Contract W3-F (surface mode, smooth-part guidance before shot #1,
 * capture profile selector, 4-LED gating on `led_sequence_supported`, and ambient dim prompt).
 */
export function resolveCaptureProfileUiState({
  rig = null,
  devices = [],
  surfaceMode = "standard",
  captureProfile = "standard_rear_1x",
  frameCount = 0,
  isRunning = false,
} = {}) {
  const ledSupported = Boolean(
    rig?.connected
    && (rig?.led_sequence_supported === true
      || Number(rig?.led_quadrants) >= 4
      || rig?.capabilities?.led_quadrants === true)
  );
  const truedepthAvailable = Array.isArray(devices)
    && devices.some((d) => d && d.truedepth_available === true);
  const normSurface = surfaceMode === "smooth_plastic" ? "smooth_plastic" : "standard";
  const reqProfile = CAPTURE_PROFILES.includes(captureProfile) ? captureProfile : "standard_rear_1x";
  const effectiveProfile = (reqProfile === "photometric_4led" && !ledSupported)
    ? "standard_rear_1x"
    : reqProfile;
  const photometricChecked = effectiveProfile === "photometric_4led" && ledSupported;
  const photometricDisabled = !ledSupported || Boolean(isRunning);
  const count = Number(frameCount);
  const showSmoothGuidance = normSurface === "smooth_plastic" && (!Number.isFinite(count) || count <= 0);
  const showAmbientPrompt = photometricChecked || (normSurface === "smooth_plastic" && ledSupported);
  const photometricHint = ledSupported
    ? AMBIENT_DIM_PROMPT
    : "Requires ESP32 rig firmware with led_sequence_supported=true.";

  return {
    ledSupported,
    truedepthAvailable,
    surfaceMode: normSurface,
    captureProfile: effectiveProfile,
    photometricChecked,
    photometricDisabled,
    showSmoothGuidance,
    smoothGuidanceText: SMOOTH_PART_GUIDANCE_TEXT,
    showAmbientPrompt,
    ambientPromptText: AMBIENT_DIM_PROMPT,
    photometricHint,
  };
}

/** Fetch paired devices from `GET /api/auth/devices` and render them into `container`. */
export async function fetchPairedDevices(container, opts = {}) {
  if (!container) return { ok: false, devices: [] };
  const fetcher = opts.fetcher || ((...args) => fetch(...args));
  try {
    const res = await fetcher("/api/auth/devices");
    if (res.status === 401 || res.status === 403) {
      const note = document.createElement("div");
      note.style.cssText = "font-size:11.5px;color:var(--muted);";
      note.textContent = "Sign in with the Studio API token above to manage paired devices and CAD permissions.";
      container.replaceChildren(note);
      return { ok: false, status: res.status, devices: [] };
    }
    if (!res.ok) return { ok: false, status: res.status, devices: [] };
    const data = await res.json();
    const devices = Array.isArray(data?.devices) ? data.devices : [];
    renderPairedDevicesList(container, devices, opts);
    return { ok: true, status: 200, devices };
  } catch (_) {
    return { ok: false, status: 0, devices: [] };
  }
}

/**
 * Format a concise plain-English summary of camera optics & LED quadrant settings
 * for the live AI Rig Control banner and Active Vision bar.
 */
export function formatActiveVisionOptics(optics) {
  if (!optics || typeof optics !== "object") return "";
  const parts = [];
  if (isNum(optics.zoom_factor)) {
    const z = Number(optics.zoom_factor);
    parts.push(`${z.toFixed(1)}×`);
  }
  if (optics.torch === true) {
    parts.push("Torch ON");
  }
  const led = Number(optics.led_mask);
  if (Number.isInteger(led) && led > 0) {
    const qMap = { 1: "LED #1", 2: "LED #2", 4: "LED #3", 8: "LED #4" };
    parts.push(qMap[led] || `LED ${led}`);
  }
  if (isNum(optics.focus_position)) {
    parts.push(`Focus ${Number(optics.focus_position).toFixed(2)}`);
  }
  if (isNum(optics.ev_bias) && Math.abs(Number(optics.ev_bias)) >= 0.05) {
    const ev = Number(optics.ev_bias);
    parts.push(`EV ${ev >= 0 ? "+" : ""}${ev.toFixed(1)}`);
  }
  return parts.join(" · ");
}

const AV_PURPOSE_LABELS = {
  cad_inspect: "CAD Close-Up",
  mesh_nbv: "Mesh NBV Infill",
  plan_nbv: "NBV Planning",
};

const AV_PHASE_HEADLINES = {
  planning: "AI PLANNING VIEWS",
  moving_rig: "AI CONTROLLING RIG",
  configuring_optics: "AI CONTROLLING RIG",
  settling: "AI CONTROLLING RIG",
  capturing: "AI CONTROLLING RIG",
  shot_saved: "AI CONTROLLING RIG",
  completed: "AI RIG RUN COMPLETE",
  aborted: "AI RIG STOPPED",
  error: "AI RIG ERROR",
};

/**
 * Pure UI view-model mapper for the live AI Rig Control banner, nav chip,
 * Motorized Rig sidebar lock notice, and CAD Active Vision live status line.
 */
export function describeActiveVisionState(activity, avStatus = null) {
  const armed = Boolean(avStatus?.session_armed);
  const used = Math.max(0, Number(avStatus?.shots_used || 0));
  const maxShots = Math.max(1, Number(avStatus?.max_shots || 12));
  const armedStandbyChip = {
    navChipVisible: armed,
    navChipTone: "warn",
    navChipText: `AI Armed (${used}/${maxShots})`,
  };

  if (!activity || typeof activity !== "object" || !activity.phase) {
    return {
      visible: false,
      isHardwareMoving: false,
      isPlanning: false,
      tone: "muted",
      modeLabel: "",
      headline: "",
      detail: "",
      poseText: "",
      opticsText: "",
      progressText: "",
      progressPct: 0,
      budgetText: armed ? `${used} / ${maxShots} shots` : "",
      canStop: false,
      canDisarm: armed,
      ...armedStandbyChip,
    };
  }

  const phase = String(activity.phase || "");
  const active = Boolean(activity.active);
  const purpose = String(activity.purpose || "");
  const isPlanning = active && phase === "planning";
  const isHardwareMoving = active && !isPlanning;
  const modeLabel = AV_PURPOSE_LABELS[purpose] || "Active Vision";
  const headline = AV_PHASE_HEADLINES[phase] || (active ? "AI CONTROLLING RIG" : "AI RIG STATUS");

  let tone = "live";
  if (isPlanning) tone = "plan";
  else if (!active && phase === "completed") tone = "ok";
  else if (!active && phase === "aborted") tone = "warn";
  else if (!active && phase === "error") tone = "bad";

  const pose = activity.actual_pose || activity.target_pose || null;
  let poseText = "";
  if (pose && isNum(pose.turntable_deg) && isNum(pose.arm_deg)) {
    const prefix = activity.actual_pose ? "" : "→ ";
    poseText = `${prefix}TT ${Number(pose.turntable_deg).toFixed(1)}° · Arm ${Number(pose.arm_deg).toFixed(1)}°`;
  }

  const opticsText = formatActiveVisionOptics(activity.optics);

  const stepIdx = Math.max(0, Number(activity.step_index || 0));
  const totalSteps = Math.max(0, Number(activity.total_steps || 0));
  const progressText = totalSteps > 0 ? `Shot ${stepIdx} / ${totalSteps}` : "";
  const progressPct = totalSteps > 0 ? Math.max(0, Math.min(100, Math.round((stepIdx / totalSteps) * 100))) : 0;

  const actUsed = isNum(activity.shots_used) ? Math.max(0, Number(activity.shots_used)) : used;
  const actLimit = isNum(activity.shot_limit) && Number(activity.shot_limit) > 0 ? Number(activity.shot_limit) : maxShots;
  const budgetText = (isNum(activity.shot_limit) || armed) ? `Budget ${actUsed} / ${actLimit}` : "";

  let navChipVisible = armed;
  let navChipTone = "warn";
  let navChipText = `AI Armed (${used}/${maxShots})`;
  if (isHardwareMoving) {
    navChipVisible = true;
    navChipTone = "ai-live";
    navChipText = totalSteps > 0 ? `AI Moving Rig (${stepIdx}/${totalSteps})` : "AI Controlling Rig";
  } else if (isPlanning) {
    navChipVisible = true;
    navChipTone = "cyan";
    navChipText = "AI Planning NBV";
  }

  return {
    visible: true,
    isHardwareMoving,
    isPlanning,
    tone,
    modeLabel,
    headline,
    detail: String(activity.message || ""),
    poseText,
    opticsText,
    progressText,
    progressPct,
    budgetText,
    canStop: isHardwareMoving,
    canDisarm: armed && !isHardwareMoving,
    navChipVisible,
    navChipTone,
    navChipText,
  };
}

const VALID_BATTERY_STATES = new Set(["charging", "full", "unplugged"]);

/**
 * Pure UI view-model mapper for connected iPhone battery status across the
 * top navigation pill, sidebar phone card badge, and status line.
 */
export function formatPhoneBatteryState(phone) {
  const rawPct = phone?.battery_pct;
  if (typeof rawPct !== "number" || !Number.isFinite(rawPct) || rawPct < 0 || rawPct > 100) {
    return {
      visible: false,
      pct: null,
      state: null,
      charging: false,
      tone: "muted",
      badgeClass: "b-muted",
      navClass: "status-chip",
      icon: "",
      shortText: "",
      navText: "",
      title: "",
    };
  }
  const pct = Math.round(rawPct);
  const rawState = typeof phone.battery_state === "string" ? phone.battery_state.trim().toLowerCase() : "";
  const state = VALID_BATTERY_STATES.has(rawState) ? rawState : null;
  const charging = state === "charging" || state === "full";
  let tone = "ok";
  if (!charging) {
    if (pct <= 10) tone = "bad";
    else if (pct <= 20) tone = "warn";
  }
  const icon = charging ? "⚡" : (pct <= 20 ? "🪫" : "🔋");
  const shortText = `${icon} ${pct}%`;
  const navText = `${icon} iPhone ${pct}%`;
  const badgeClass = tone === "bad" ? "b-fail" : (tone === "warn" ? "b-a" : "b-pass");
  const navClass = tone === "bad"
    ? "status-chip batt-bad"
    : (tone === "warn" ? "status-chip batt-warn" : (charging ? "status-chip batt-charging" : "status-chip"));
  const stateLabel = state === "charging"
    ? "charging"
    : (state === "full"
      ? "fully charged"
      : (state === "unplugged"
        ? (pct <= 20 ? "unplugged — low battery, plug in soon" : "unplugged")
        : (pct <= 20 ? "low battery, plug in soon" : "battery level")));
  return {
    visible: true,
    pct,
    state,
    charging,
    tone,
    badgeClass,
    navClass,
    icon,
    shortText,
    navText,
    title: `iPhone battery: ${pct}% (${stateLabel})`,
  };
}
