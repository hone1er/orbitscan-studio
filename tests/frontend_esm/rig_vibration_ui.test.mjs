// SPDX-License-Identifier: AGPL-3.0-or-later
import test from "node:test";
import assert from "node:assert/strict";

import {
  formatVibrationBadge,
  buildSpectrumSvg,
  createRigVibrationController,
} from "../../frontend/assets/js/rig_vibration_ui.js";

function makeFakeElement(tag) {
  const attrs = new Map();
  const listeners = new Map();
  const node = {
    tagName: String(tag).toUpperCase(),
    id: "",
    className: "",
    type: "",
    value: "",
    checked: false,
    disabled: false,
    textContent: "",
    style: { cssText: "" },
    children: [],
    setAttribute(k, v) { attrs.set(String(k), String(v)); },
    getAttribute(k) { return attrs.get(String(k)) ?? null; },
    addEventListener(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    appendChild(child) { this.children.push(child); return child; },
    replaceChildren(...items) { this.children = [...items]; },
    queryAll(pred, out = []) {
      if (pred(this)) out.push(this);
      for (const ch of this.children) {
        if (ch && typeof ch.queryAll === "function") ch.queryAll(pred, out);
      }
      return out;
    },
    innerHTML: undefined,
  };
  return node;
}

function makeFakeDoc() {
  return {
    createElement: (t) => makeFakeElement(t),
    createElementNS: (_ns, t) => makeFakeElement(t),
    createTextNode: (txt) => ({ nodeType: 3, textContent: String(txt) }),
  };
}

test("formatVibrationBadge reflects active shaper, measured sway, and default state", () => {
  assert.deepEqual(formatVibrationBadge(null, null), { cls: "b-muted", text: "Tune Vibration" });
  assert.deepEqual(
    formatVibrationBadge({ turntable: { freq_hz: 4.15 }, recommended_shot_settle_ms: 820 }, null),
    { cls: "b-a", text: "Sway 4.2 Hz · 820ms" },
  );
  assert.deepEqual(
    formatVibrationBadge(null, { input_shaper: { type: "zvd", tt_freq_hz: 4.1 } }),
    { cls: "b-pass", text: "Shaper ZVD · 4.1 Hz" },
  );
});

test("buildSpectrumSvg renders SVG polyline & peak marker without innerHTML", () => {
  const doc = makeFakeDoc();
  const svg = buildSpectrumSvg(doc, { freqs_hz: [1, 2, 4.1, 6, 8], power_db: [-20, -10, 0, -12, -25] }, 4.1);
  assert.equal(svg.tagName, "SVG");
  assert.equal(svg.getAttribute("data-testid"), "vib-spectrum-svg");
  const polys = svg.queryAll((n) => n.tagName === "POLYLINE");
  assert.equal(polys.length, 1);
  assert.equal(svg.innerHTML, undefined);
  const labels = svg.queryAll((n) => n.tagName === "TEXT" && n.textContent.includes("4.10 Hz"));
  assert.equal(labels.length, 1);
});

test("createRigVibrationController handles legacy firmware, XSS strings, run & apply", async () => {
  const doc = makeFakeDoc();
  const modalEl = makeFakeElement("div");
  const pillBtnEl = makeFakeElement("button");
  const calls = [];
  const toasts = [];
  const fetchFn = async (url, opts) => {
    calls.push({ url, opts });
    if (url.endsWith("/status")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          shaper_supported: false,
          imu_available: false,
          rig_connected: true,
          arm_homed: true,
          input_shaper: { type: "none", tt_freq_hz: 0, elev_freq_hz: 0, damping: 0.05 },
          saved_profile: null,
        }),
      };
    }
    if (url.endsWith("/calibrate")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          profile: {
            recommended_shaper: "zvd",
            applied_to_rig: false,
            recommended_shot_settle_ms: 780,
            turntable: { freq_hz: 4.1, damping: 0.05, peak_gyro_deg_s: 6.4, snr: 18, spectrum: { freqs_hz: [1, 4.1, 8], power_db: [-20, 0, -20] } },
          },
          rig_status: { input_shaper: { type: "none", tt_freq_hz: 0, elev_freq_hz: 0, damping: 0.05 } },
        }),
      };
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({ input_shaper: { type: "zvd", tt_freq_hz: 4.1, elev_freq_hz: 0, damping: 0.05 } }),
    };
  };

  const ctrl = createRigVibrationController({
    modalEl,
    pillBtnEl,
    doc,
    fetchFn,
    showToast: (t, b, tone) => toasts.push({ t, b, tone }),
    getRigStatus: () => ({ connected: true, shaper_supported: false, input_shaper: { type: "none", tt_freq_hz: 0 } }),
  });

  ctrl.open();
  await new Promise((r) => setTimeout(r, 10));
  const legacyBanners = modalEl.queryAll((n) => n.getAttribute("data-testid") === "vib-legacy-fw-banner");
  assert.equal(legacyBanners.length, 1);
  const imuTips = modalEl.queryAll((n) => n.getAttribute("data-testid") === "vib-imu-tip");
  assert.equal(imuTips.length, 1);

  await ctrl.runCalibration();
  assert.equal(calls.some((c) => c.url.endsWith("/calibrate")), true);
  assert.equal(pillBtnEl.textContent, "Sway 4.1 Hz · 780ms");

  // XSS message renders strictly as textContent
  ctrl.applyLiveUpdate({ active: false, phase: "error", pct: 0, message: "<img src=x onerror=alert(1)>" });
  const errBanner = modalEl.queryAll((n) => n.getAttribute("data-testid") === "vib-error-banner")[0];
  assert.equal(errBanner.textContent, "<img src=x onerror=alert(1)>");
  assert.equal(modalEl.queryAll((n) => n.tagName === "IMG").length, 0);

  await ctrl.applyShaper();
  assert.equal(calls.some((c) => c.url.endsWith("/apply")), true);
  assert.equal(toasts.some((x) => x.tone === "ok"), true);
});
