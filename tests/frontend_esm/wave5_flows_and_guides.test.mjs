// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  canRunJointRecon,
  resolveDefaultDualPassMethod,
  buildDualPassRequest,
  classifyStitchAlignment,
  formatPass1Summary,
  shouldShowFlipRecommendation,
  formatFlipPassBannerState,
} from "../../frontend/assets/js/dual_pass_flow.js";

import {
  BENCH_HONESTY_DEFAULT,
  isSafetyGateSatisfied,
  canAdvanceFromStep,
  evaluateBuckVoltage,
  applyProbeOutcome,
  buildBenchSignoffPayload,
  readLocalSignoff,
  statusPillInfo,
  createBenchWizardController,
} from "../../frontend/assets/js/bench_wizard.js";

import {
  isSafeGuideUrl,
  renderSafeMarkdown,
  createInteractiveViewerIframe,
  filterGuidesCatalog,
  findGuideForPrintKit,
} from "../../frontend/assets/js/guides_hub.js";

function createStrictFakeDom() {
  class FakeTextNode {
    constructor(text) {
      this.nodeType = 3;
      this._text = String(text ?? "");
    }
    get textContent() {
      return this._text;
    }
    set textContent(v) {
      this._text = String(v ?? "");
    }
  }

  class FakeElement {
    constructor(tag) {
      this.nodeType = 1;
      this.tagName = String(tag).toUpperCase();
      this.className = "";
      this.id = "";
      this.type = "";
      this.title = "";
      this.src = "";
      this.alt = "";
      this.target = "";
      this.rel = "";
      this.referrerPolicy = "";
      this.tabIndex = 0;
      this.dataset = {};
      this.style = {};
      this.attributes = Object.create(null);
      this.children = [];
      this._textContent = "";
      this._listeners = new Map();
    }
    set innerHTML(_v) {
      throw new Error("innerHTML assignment is strictly forbidden");
    }
    get textContent() {
      if (this.children.length) {
        return this.children.map((c) => c.textContent).join("");
      }
      return this._textContent;
    }
    set textContent(v) {
      this.children = [];
      this._textContent = String(v ?? "");
    }
    setAttribute(k, v) {
      this.attributes[String(k)] = String(v);
    }
    getAttribute(k) {
      return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null;
    }
    appendChild(child) {
      this.children.push(child);
      return child;
    }
    replaceChildren(...nodes) {
      this.children = [...nodes];
      this._textContent = "";
    }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
    }
    click() {
      for (const fn of this._listeners.get("click") || []) {
        fn({ type: "click", currentTarget: this, target: this });
      }
    }
    findAll(pred) {
      const out = [];
      const walk = (node) => {
        if (node.nodeType === 1) {
          if (pred(node)) out.push(node);
          for (const c of node.children || []) walk(c);
        }
      };
      walk(this);
      return out;
    }
  }

  return {
    createElement: (tag) => new FakeElement(tag),
    createTextNode: (txt) => new FakeTextNode(txt),
  };
}

describe("dual_pass_flow.js", () => {
  it("canRunJointRecon requires photo frames from both passes", () => {
    assert.equal(canRunJointRecon({ frame_count: 24 }, { frames: ["a.jpg", "b.jpg"] }), true);
    assert.equal(canRunJointRecon({ frame_count: 24 }, { frame_count: 0 }), false);
    assert.equal(canRunJointRecon({ frames: [] }, { frame_count: 18 }), false);
    assert.equal(canRunJointRecon(null, { frame_count: 18 }), false);
    assert.equal(canRunJointRecon({ frame_count: 12 }, null), false);
  });

  it("resolveDefaultDualPassMethod defaults to joint_recon when photos exist and falls back cleanly otherwise", () => {
    assert.deepEqual(resolveDefaultDualPassMethod({ frame_count: 30 }, { frame_count: 28 }), {
      method: "joint_recon",
      jointAllowed: true,
      disabledReason: "",
    });
    assert.deepEqual(resolveDefaultDualPassMethod({ frame_count: 30 }, null), {
      method: "joint_recon",
      jointAllowed: true,
      disabledReason: "",
    });
    assert.deepEqual(resolveDefaultDualPassMethod({ frame_count: 0 }, { frame_count: 28 }), {
      method: "mesh_stitch",
      jointAllowed: false,
      disabledReason: "Requires photos from both passes",
    });
    assert.deepEqual(resolveDefaultDualPassMethod({ frame_count: 30 }, { frame_count: 0 }), {
      method: "mesh_stitch",
      jointAllowed: false,
      disabledReason: "Requires photos from both passes",
    });
    assert.deepEqual(resolveDefaultDualPassMethod(null, null), {
      method: "mesh_stitch",
      jointAllowed: false,
      disabledReason: "Requires photos from both passes",
    });
  });

  it("buildDualPassRequest targets joint-reconstruct vs stitch-flip with encoded IDs", () => {
    const joint = buildDualPassRequest("pass a/1", "pass-b-2", {
      method: "joint_recon",
      detail: "high",
      maskBackground: true,
    });
    assert.equal(joint.url, "/api/sessions/pass%20a%2F1/joint-reconstruct");
    assert.deepEqual(joint.body, {
      pass_b_session_id: "pass-b-2",
      mask_background: true,
      detail: "high",
    });

    const stitch = buildDualPassRequest("pass-a", "pass-b", {
      method: "mesh_stitch",
      mergeMode: "union",
    });
    assert.equal(stitch.url, "/api/sessions/pass-a/stitch-flip");
    assert.deepEqual(stitch.body, {
      flip_session_id: "pass-b",
      merge_mode: "union",
    });
  });

  it("classifyStitchAlignment reports Clean Alignment, Slight Seam Drift, and Alignment Mismatch", () => {
    const clean = classifyStitchAlignment({ icp_rms_mm: 0.42, fit_quality: "good" });
    assert.equal(clean.level, "pass");
    assert.equal(clean.badgeCls, "b-pass");
    assert.equal(clean.badgeText, "Clean Alignment");

    const drift = classifyStitchAlignment({ icp_rms_mm: 1.75 });
    assert.equal(drift.level, "warn");
    assert.equal(drift.badgeCls, "b-warn");
    assert.match(drift.badgeText, /^Slight Seam Drift \(1\.75 mm RMS\)$/);

    const driftWarn = classifyStitchAlignment({ fit_warning: true });
    assert.equal(driftWarn.level, "warn");
    assert.equal(driftWarn.badgeText, "Slight Seam Drift");

    const mismatch = classifyStitchAlignment({ icp_rms_mm: 4.1 });
    assert.equal(mismatch.level, "fail");
    assert.equal(mismatch.badgeCls, "b-fail");
    assert.match(mismatch.badgeText, /^Alignment Mismatch \(4\.10 mm RMS\)$/);

    const mismatchPoor = classifyStitchAlignment({ fit_quality: "poor" });
    assert.equal(mismatchPoor.level, "fail");
    assert.equal(mismatchPoor.badgeText, "Alignment Mismatch");
  });

  it("formatPass1Summary formats photo count and optional mm extents", () => {
    assert.equal(formatPass1Summary(null), "No project selected");
    assert.equal(
      formatPass1Summary({ frame_count: 42, metrology: { dimensions_mm: { x: 112.4, y: 63.6, z: 28.2 } } }),
      "42 photos · 112 × 64 × 28 mm"
    );
    assert.equal(formatPass1Summary({ frame_count: 1 }), "1 photo");
    assert.equal(formatPass1Summary({ dimensions_mm: [40, 30, 20] }), "Imported mesh · 40 × 30 × 20 mm");
  });

  it("shouldShowFlipRecommendation gates on recommended, unstitched, Pass 1, and dismissal", () => {
    const baseSession = {
      id: "s1",
      active_scan_pass: 1,
      metrology: {
        triangle_count: 1000,
        flip_recommendation: {
          recommended: true,
          severity: "strong",
          score: 0.85,
          headline: "Flip & rescan strongly recommended",
        },
      },
    };
    const shown = shouldShowFlipRecommendation(baseSession);
    assert.equal(shown.show, true);
    assert.ok(shown.key.includes("s1:strong:0.85:1000"));
    assert.equal(shouldShowFlipRecommendation(baseSession, { dismissedKey: shown.key }).show, false);
    assert.equal(shouldShowFlipRecommendation({ ...baseSession, active_scan_pass: 2 }).show, false);
    assert.equal(shouldShowFlipRecommendation({ ...baseSession, dual_pass_stitch: { icp_rms_mm: 0.4 } }).show, false);
    assert.equal(
      shouldShowFlipRecommendation({
        ...baseSession,
        metrology: { flip_recommendation: { recommended: false, severity: "none" } },
      }).show,
      false
    );
  });

  it("formatFlipPassBannerState computes Pass 1 / Pass 2 counts and action readiness", () => {
    assert.equal(formatFlipPassBannerState(null).visible, false);
    assert.equal(formatFlipPassBannerState({ id: "s1", active_scan_pass: 1 }).visible, false);

    const capturing = formatFlipPassBannerState({
      id: "s1",
      active_scan_pass: 2,
      flip_pass: { status: "capturing", auto_stitch: true },
      frames: [
        { scan_pass: 1, analysis: { verdict: "pass" } },
        ...Array.from({ length: 6 }, () => ({ scan_pass: 2, analysis: { verdict: "pass" } })),
        { scan_pass: 2, analysis: { verdict: "reject" } },
      ],
    });
    assert.equal(capturing.visible, true);
    assert.equal(capturing.pass1Count, 1);
    assert.equal(capturing.pass2Count, 7);
    assert.equal(capturing.pass2Usable, 6);
    assert.equal(capturing.canBuildPass2, true);
    assert.equal(capturing.canStitchNow, false);

    const ready = formatFlipPassBannerState({
      id: "s1",
      active_scan_pass: 1,
      flip_pass: { status: "ready_to_stitch", pass2_stl: "pass2_calibrated_part_mm.stl", pass1_frame_count: 24, pass2_frame_count: 18, pass2_usable_count: 18 },
    });
    assert.equal(ready.visible, true);
    assert.equal(ready.canStitchNow, true);
    assert.match(ready.headline, /Ready to Stitch/i);
  });
});

describe("bench_wizard.js", () => {
  it("exposes honest default status text", () => {
    assert.equal(BENCH_HONESTY_DEFAULT, "CAD & Simulation Verified · Not Yet Physically Bench-Tested");
  });

  it("Step 0 safety gate requires BOTH checkboxes before advancing", () => {
    const none = { usbUnplugged: false, phoneOffArmClear: false };
    const onlyUsb = { usbUnplugged: true, phoneOffArmClear: false };
    const onlyArm = { usbUnplugged: false, phoneOffArmClear: true };
    const both = { usbUnplugged: true, phoneOffArmClear: true };

    assert.equal(isSafetyGateSatisfied(none), false);
    assert.equal(isSafetyGateSatisfied(onlyUsb), false);
    assert.equal(isSafetyGateSatisfied(onlyArm), false);
    assert.equal(isSafetyGateSatisfied(both), true);

    assert.equal(canAdvanceFromStep({ safetyGate: none }, 0), false);
    assert.equal(canAdvanceFromStep({ safetyGate: onlyUsb }, 0), false);
    assert.equal(canAdvanceFromStep({ safetyGate: onlyArm }, 0), false);
    assert.equal(canAdvanceFromStep({ safetyGate: both }, 0), true);
  });

  it("evaluateBuckVoltage passes strictly inside 4.90-5.10 V", () => {
    assert.equal(evaluateBuckVoltage("").valid, false);
    assert.equal(evaluateBuckVoltage("4.90").inRange, true);
    assert.equal(evaluateBuckVoltage("5.00").inRange, true);
    assert.equal(evaluateBuckVoltage(5.1).inRange, true);
    assert.equal(evaluateBuckVoltage(4.85).inRange, false);
    assert.equal(evaluateBuckVoltage(4.85).cls, "b-fail");
    assert.equal(evaluateBuckVoltage(5.25).inRange, false);
    assert.equal(evaluateBuckVoltage(5.25).cls, "b-fail");
  });

  it("Step 4 applyProbeOutcome resets on 'up' with profile-specific hint and passes on 'down'", () => {
    const upXl = applyProbeOutcome({ status: "pass", passed: true, attempts: 0 }, "up", "autorig_xl");
    assert.equal(upXl.status, "needs_reprobe");
    assert.equal(upXl.passed, false);
    assert.equal(upXl.needsInvertHint, true);
    assert.equal(upXl.attempts, 1);
    assert.match(upXl.guidance, /elev_dir_invert/);

    const upCompact = applyProbeOutcome({ status: "pending", passed: false, attempts: 1 }, "up", "compact");
    assert.equal(upCompact.status, "needs_reprobe");
    assert.equal(upCompact.passed, false);
    assert.equal(upCompact.needsInvertHint, true);
    assert.equal(upCompact.attempts, 2);
    assert.match(upCompact.guidance, /coil pair/i);

    const down = applyProbeOutcome(upXl, "down", "autorig_xl");
    assert.equal(down.status, "pass");
    assert.equal(down.passed, true);
    assert.equal(down.needsInvertHint, false);
    assert.equal(down.attempts, 2);
    assert.equal(canAdvanceFromStep({ probe: upXl }, 4), false);
    assert.equal(canAdvanceFromStep({ probe: down }, 4), true);
  });

  it("buildBenchSignoffPayload builds valid filename, schema, honesty note, and step verdicts", () => {
    const fixedNow = new Date("2026-12-23T02:00:00.000Z");
    const ok = buildBenchSignoffPayload(
      {
        rigProfile: "autorig_xl",
        telemetry: { fw_version: "1.2.3", display_detected: true, arm_homed: true, elev_dir_invert: true },
        safetyGate: { usbUnplugged: true, phoneOffArmClear: true },
        buckVoltageV: "5.02",
        gpio14Verified: true,
        gpio27Verified: true,
        lcdStatus: "pass",
        probe: { status: "pass", attempts: 2 },
        elevDirInvert: true,
        armHomed: true,
        homeConfirmed: true,
        spinStatus: "pass",
        notes: "Smooth motion verified.",
      },
      fixedNow
    );
    assert.equal(ok.filename, "orbitscan-bench-signoff-autorig_xl-2026-12-23.json");
    assert.equal(ok.payload.schema_version, 1);
    assert.equal(ok.payload.rig_profile, "autorig_xl");
    assert.equal(ok.payload.fw_version, "1.2.3");
    assert.equal(ok.payload.hardware_status_note, BENCH_HONESTY_DEFAULT);
    assert.equal(ok.payload.date, "2026-12-23");
    assert.equal(ok.payload.overall_pass, true);
    assert.equal(ok.payload.steps.step1_buck_voltage.voltage_v, 5.02);
    assert.equal(ok.payload.steps.step4_arm_probe.attempts, 2);
    assert.equal(ok.payload.notes, "Smooth motion verified.");

    const failed = buildBenchSignoffPayload(
      {
        rigProfile: "compact",
        safetyGate: { usbUnplugged: true, phoneOffArmClear: true },
        buckVoltageV: "5.25",
        gpio14Verified: true,
        gpio27Verified: true,
        lcdStatus: "skipped_not_installed",
        probe: { status: "pass", attempts: 1 },
        homeConfirmed: true,
        spinStatus: "pass",
      },
      fixedNow
    );
    assert.equal(failed.filename, "orbitscan-bench-signoff-compact-2026-12-23.json");
    assert.equal(failed.payload.overall_pass, false);
    assert.equal(failed.payload.steps.step1_buck_voltage.passed, false);
    assert.equal(failed.payload.steps.step3_lcd_1602a.passed, true);
  });

  it("Kai honesty: readLocalSignoff and statusPillInfo require overall_pass === true, and failed Step 6 blocks sign-off while keeping JSON export enabled", async () => {
    const prevStorage = globalThis.localStorage;
    const prevDoc = globalThis.document;
    const store = new Map();
    globalThis.localStorage = {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
    };
    const doc = createStrictFakeDom();
    globalThis.document = doc;
    try {
      store.set(
        "orbitscan.benchSignoff.v1",
        JSON.stringify({
          compact: { date: "2026-12-23", overall_pass: false },
          autorig_xl: { date: "2026-12-23", overall_pass: true },
        })
      );
      assert.equal(readLocalSignoff("compact"), "");
      assert.equal(readLocalSignoff("autorig_xl"), "2026-12-23");

      assert.equal(statusPillInfo({ localSignoffDate: "2026-12-23", localSignoffOverallPass: false }).cls, "b-warn");
      assert.equal(statusPillInfo({ localSignoffDate: "2026-12-23", localSignoffOverallPass: false }).text, BENCH_HONESTY_DEFAULT);
      assert.equal(statusPillInfo({ localSignoffDate: "2026-12-23", localSignoffOverallPass: true }).cls, "b-pass");

      // Walk wizard through Steps 0..6, flip elev_dir_invert AFTER passing probe (Kai Safety!),
      // then fail Step 6 and verify sign-off button is disabled while export remains enabled.
      const modalEl = doc.createElement("div");
      const rigPosts = [];
      let wizard = null;
      try {
        wizard = createBenchWizardController({
          modalEl,
          openModalFn: () => {},
          closeModalFn: () => {},
          fetcher: async (url, opts) => {
            if (opts?.method === "POST") rigPosts.push({ url, body: JSON.parse(opts.body) });
            return {
              ok: true,
              status: 200,
              json: async () => ({
                connected: true,
                arm_homed: true,
                home_switch_triggered: true,
                button_pressed: true,
                button_trigger_seq: 2,
                display_detected: false,
                elev_dir_invert: true,
              }),
            };
          },
          toastFn: () => {},
        });

        wizard.open("autorig_xl");
        // Step 0 -> Step 1
        const chkUsb = modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-chk-usb")[0];
        const chkPhone = modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-chk-phone")[0];
        chkUsb.checked = true;
        chkUsb._listeners.get("change")?.forEach((fn) => fn({ target: chkUsb }));
        chkPhone.checked = true;
        chkPhone._listeners.get("change")?.forEach((fn) => fn({ target: chkPhone }));
        modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-begin-btn")[0].click();

        // Step 1 -> Step 2 (5.00 V)
        const buck = modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-buck-input")[0];
        buck.value = "5.00";
        buck._listeners.get("input")?.forEach((fn) => fn({ target: buck }));
        modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-next-btn")[0].click();

        // Wait for Step 2 initial poll to verify GPIO14 & GPIO27, then advance to Step 3
        await new Promise((r) => setTimeout(r, 10));
        modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-next-btn")[0].click();

        // Step 3 -> Step 4 (skip LCD)
        const skipLcdBtn = modalEl.findAll((n) => n.tagName === "BUTTON" && n.textContent.includes("Skip"))[0];
        assert.ok(skipLcdBtn, "Expected Skip LCD button on Step 3");
        skipLcdBtn.click();
        modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-next-btn")[0].click();

        // Step 4: pass probe, THEN flip elev_dir_invert -> must reset probe to needs_reprobe & passed=false!
        modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-probe-down-btn")[0].click();
        assert.equal(wizard.getState().probe.status, "pass");
        assert.equal(wizard.getState().probe.passed, true);

        const invertBtn = modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-invert-elev-btn")[0];
        assert.ok(invertBtn, "Expected elev_dir_invert toggle button on Step 4");
        invertBtn.click();
        await new Promise((r) => setTimeout(r, 10));
        assert.equal(wizard.getState().probe.status, "needs_reprobe");
        assert.equal(wizard.getState().probe.passed, false);
        assert.equal(modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-next-btn")[0].disabled, true);

        // Re-pass probe -> Step 5 -> confirm home -> Step 6
        modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-probe-down-btn")[0].click();
        modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-next-btn")[0].click();
        const homeChk = modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-home-confirm-chk")[0];
        homeChk.checked = true;
        homeChk._listeners.get("change")?.forEach((fn) => fn({ target: homeChk }));
        modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-next-btn")[0].click();

        // Step 6: mark Fail -> Record Local Sign-Off MUST be disabled, Export JSON MUST remain enabled!
        modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-spin-fail-btn")[0].click();
        const signoffBtn = modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-signoff-btn")[0];
        const exportBtn = modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-export-btn")[0];
        assert.equal(Boolean(signoffBtn.disabled), true);
        assert.equal(Boolean(exportBtn.disabled), false);

        // Switching Step 6 to Pass enables Record Local Sign-Off!
        modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-spin-pass-btn")[0].click();
        assert.equal(Boolean(modalEl.findAll((n) => n.getAttribute("data-testid") === "bench-signoff-btn")[0].disabled), false);
      } finally {
        wizard?.close();
      }
    } finally {
      if (prevStorage === undefined) delete globalThis.localStorage;
      else globalThis.localStorage = prevStorage;
      if (prevDoc === undefined) delete globalThis.document;
      else globalThis.document = prevDoc;
    }
  });
});

describe("guides_hub.js", () => {
  it("isSafeGuideUrl blocks dangerous schemes, protocol-relative URLs, and path traversal", () => {
    assert.equal(isSafeGuideUrl("javascript:alert(1)"), "");
    assert.equal(isSafeGuideUrl("JAVASCRIPT:alert(1)"), "");
    assert.equal(isSafeGuideUrl("data:text/html,<script>alert(1)</script>"), "");
    assert.equal(isSafeGuideUrl("vbscript:msgbox(1)"), "");
    assert.equal(isSafeGuideUrl("//evil.example/payload.js"), "");
    assert.equal(isSafeGuideUrl("/guides/../../etc/passwd"), "");
    assert.equal(isSafeGuideUrl("/guides/interactive/../secret.html"), "");
    assert.equal(isSafeGuideUrl("/guides/a\\b"), "");
    assert.equal(isSafeGuideUrl("foo\nbar"), "");

    assert.equal(isSafeGuideUrl("/guides/wiring/compact.md"), "/guides/wiring/compact.md");
    assert.equal(isSafeGuideUrl("#step-2-wiring"), "#step-2-wiring");
    assert.equal(isSafeGuideUrl("https://example.com/docs"), "https://example.com/docs");
    assert.equal(isSafeGuideUrl("http://example.com/docs"), "http://example.com/docs");
  });

  it("renderSafeMarkdown neutralizes raw HTML XSS and renders headings, code+Copy, alerts, lists, tables, and safe links/images", () => {
    const doc = createStrictFakeDom();
    const copied = [];
    const md = [
      "# Main Heading",
      "",
      "<script>alert(1)</script>",
      "",
      "<img src=x onerror=alert(1)>",
      "",
      "> [!WARNING]",
      "> Unplug USB before adjusting buck pot.",
      "",
      "```bash",
      "echo ok",
      "```",
      "",
      "- Item one",
      "- Item two",
      "",
      "1. First",
      "2. Second",
      "",
      "| Pin | Role |",
      "| :--- | ---: |",
      "| GPIO 14 | Home |",
      "| GPIO 27 | Button |",
      "",
      "Safe [Docs](/guides/setup.md) and [Ext](https://example.com) and ![Diag](/guides/diagram.svg).",
      "Unsafe [Bad](javascript:alert(1)) and ![BadImg](data:text/html,xss).",
    ].join("\n");

    const root = renderSafeMarkdown(md, {
      doc,
      onCopyCode: (code) => copied.push(code),
    });

    // Zero script or injected XSS img elements
    assert.equal(root.findAll((n) => n.tagName === "SCRIPT").length, 0);
    const imgs = root.findAll((n) => n.tagName === "IMG");
    assert.equal(imgs.length, 1);
    assert.equal(imgs[0].src, "/guides/diagram.svg");
    assert.equal(imgs[0].alt, "Diag");

    // Raw XSS payloads are strictly inert text
    assert.match(root.textContent, /<script>alert\(1\)<\/script>/);
    assert.match(root.textContent, /<img src=x onerror=alert\(1\)>/);

    // Headings
    const h1 = root.findAll((n) => n.tagName === "H1");
    assert.equal(h1.length, 1);
    assert.equal(h1[0].textContent, "Main Heading");

    // GitHub alert
    const alerts = root.findAll((n) => n.className.includes("guide-alert-warning"));
    assert.equal(alerts.length, 1);
    assert.equal(alerts[0].dataset.alertType, "warning");
    assert.match(alerts[0].textContent, /Unplug USB before adjusting buck pot/);

    // Code block + Copy button
    const codes = root.findAll((n) => n.tagName === "CODE" && n.className === "language-bash");
    assert.equal(codes.length, 1);
    assert.equal(codes[0].textContent, "echo ok");
    const copyBtns = root.findAll((n) => n.className.includes("guide-copy-btn"));
    assert.equal(copyBtns.length, 1);
    copyBtns[0].click();
    assert.deepEqual(copied, ["echo ok"]);

    // Lists
    assert.equal(root.findAll((n) => n.tagName === "UL").length, 1);
    assert.equal(root.findAll((n) => n.tagName === "OL").length, 1);
    assert.equal(root.findAll((n) => n.tagName === "LI").length, 4);

    // Scrollable pipe table
    const tableWraps = root.findAll((n) => n.className === "guide-table-scroll");
    assert.equal(tableWraps.length, 1);
    assert.equal(tableWraps[0].style.overflowX, "auto");
    assert.equal(root.findAll((n) => n.tagName === "TH").length, 2);
    assert.equal(root.findAll((n) => n.tagName === "TD").length, 4);

    // Safe links only (unsafe javascript: link stripped to plain text)
    const links = root.findAll((n) => n.tagName === "A");
    assert.deepEqual(
      links.map((a) => a.getAttribute("href")),
      ["/guides/setup.md", "https://example.com"]
    );
    assert.equal(links[1].rel, "noopener noreferrer");
    assert.equal(links[1].target, "_blank");
    assert.match(root.textContent, /Bad/);
  });

  it("createInteractiveViewerIframe enforces script-only sandbox without allow-same-origin and allowlisted path", () => {
    const doc = createStrictFakeDom();
    const iframe = createInteractiveViewerIframe("/guides/interactive/wiring_map.html", "Wiring Viewer", doc);
    assert.equal(iframe.tagName, "IFRAME");
    assert.equal(iframe.getAttribute("sandbox"), "allow-scripts");
    assert.equal(iframe.getAttribute("sandbox").includes("allow-same-origin"), false);
    assert.equal(iframe.referrerPolicy, "no-referrer");
    assert.equal(iframe.getAttribute("referrerpolicy"), "no-referrer");
    assert.equal(iframe.src, "/guides/interactive/wiring_map.html");
    assert.equal(iframe.title, "Wiring Viewer");

    // Rejects non-allowlisted / traversal / external / dangerous URLs
    assert.throws(() => createInteractiveViewerIframe("/guides/wiring/compact.html", "Bad", doc), /Invalid interactive viewer URL/);
    assert.throws(() => createInteractiveViewerIframe("/guides/interactive/", "Empty", doc), /Invalid interactive viewer URL/);
    assert.throws(() => createInteractiveViewerIframe("/guides/interactive/../secret.html", "Traversal", doc), /Invalid interactive viewer URL/);
    assert.throws(() => createInteractiveViewerIframe("https://evil.example/viewer.html", "External", doc), /Invalid interactive viewer URL/);
    assert.throws(() => createInteractiveViewerIframe("javascript:alert(1)", "JS", doc), /Invalid interactive viewer URL/);
  });

  it("filterGuidesCatalog and findGuideForPrintKit filter and rank deterministically", () => {
    const catalog = [
      { id: "g1", title: "Compact Wiring", category: "wiring", summary: "ESP32 pinout", kit_id: "compact" },
      { id: "g2", title: "Compact Print Guide", category: "print_kits", summary: "PLA settings", kit_id: "compact" },
      { id: "g3", title: "Compact BOM", category: "bom", summary: "Screws and bearings", kit_id: "compact" },
      { id: "g4", title: "XL BOM", category: "bom", summary: "Belt and pulleys", kit_id: "xl" },
    ];

    const filtered = filterGuidesCatalog(catalog, "compact", "bom");
    assert.equal(filtered.allMatches.length, 3);
    assert.deepEqual(filtered.countsByCategory, { all: 3, wiring: 1, print_kits: 1, bom: 1 });
    assert.deepEqual(filtered.visibleMatches.map((g) => g.id), ["g3"]);

    const multiToken = filterGuidesCatalog(catalog, "belt pulleys");
    assert.deepEqual(multiToken.visibleMatches.map((g) => g.id), ["g4"]);

    assert.equal(findGuideForPrintKit(catalog, "compact")?.id, "g2");
    assert.equal(findGuideForPrintKit(catalog, "xl")?.id, "g4");
    assert.equal(findGuideForPrintKit(catalog, "missing"), null);
  });
});
