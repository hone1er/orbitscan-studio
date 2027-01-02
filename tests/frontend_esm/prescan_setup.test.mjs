// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import {
  formatZoomFactor,
  formatOpticsPlanChips,
  renderPrescanSetupBanner,
} from "../../frontend/assets/js/prescan_setup.js";

function createStrictFakeDom() {
  class FakeElement {
    constructor(tag) {
      this.nodeType = 1;
      this.tagName = String(tag).toUpperCase();
      this.className = "";
      this.id = "";
      this.type = "";
      this.disabled = false;
      this.hidden = false;
      this.dataset = {};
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
      if (this.disabled) return;
      for (const fn of this._listeners.get("click") || []) {
        fn({ type: "click", currentTarget: this, target: this });
      }
    }
    findAll(pred) {
      const out = [];
      const walk = (node) => {
        if (node && node.nodeType === 1) {
          if (pred(node)) out.push(node);
          for (const c of node.children || []) walk(c);
        }
      };
      walk(this);
      return out;
    }
    byTestId(id) {
      return this.findAll((n) => n.getAttribute("data-testid") === id)[0] || null;
    }
  }

  return {
    createElement: (tag) => new FakeElement(tag),
  };
}

describe("prescan_setup.js hygiene & formatting", () => {
  it("starts with SPDX header and contains zero innerHTML references", () => {
    const src = readFileSync(resolve("frontend/assets/js/prescan_setup.js"), "utf8");
    assert.equal(src.startsWith("// SPDX-License-Identifier: AGPL-3.0-or-later"), true);
    assert.equal(src.includes("innerHTML"), false);
  });

  it("formats continuous zoom factors preserving fine decimals cleanly", () => {
    assert.equal(formatZoomFactor(1.75), "1.75×");
    assert.equal(formatZoomFactor(2.42), "2.42×");
    assert.equal(formatZoomFactor(1.73), "1.73×");
    assert.equal(formatZoomFactor(2.0), "2.0×");
    assert.equal(formatZoomFactor(1), "1.0×");
    assert.equal(formatZoomFactor(1.5), "1.5×");
    assert.equal(formatZoomFactor(null), "1.0×");
  });

  it("builds optics plan summary chips for zoom, focus, stack, torch, EV, and override", () => {
    const chips = formatOpticsPlanChips({
      zoom_factor: 1.73,
      focus_mode: "manual",
      focus_position: 0.44,
      focus_bracket_count: 3,
      torch: true,
      ev_bias: 0.3,
      calibration_overridden: true,
    });
    const labels = chips.map((c) => c.label);
    assert.deepEqual(labels, [
      "Zoom 1.73×",
      "Focus 0.44",
      "3-plane stack",
      "Torch ON",
      "EV +0.3",
      "Scale override",
    ]);
  });
});

describe("renderPrescanSetupBanner states & callbacks", () => {
  it("hides cleanly on idle and cancelled states", () => {
    const doc = createStrictFakeDom();
    const banner = doc.createElement("div");

    renderPrescanSetupBanner(doc, banner, { prescanSetup: { status: "idle" } });
    assert.equal(banner.hidden, true);
    assert.equal(banner.children.length, 0);

    renderPrescanSetupBanner(doc, banner, { prescanSetup: { status: "cancelled" } });
    assert.equal(banner.hidden, true);
  });

  it("renders probing banner with Cancel callback", () => {
    const doc = createStrictFakeDom();
    const banner = doc.createElement("div");
    let cancelled = 0;

    renderPrescanSetupBanner(doc, banner, {
      prescanSetup: {
        status: "probing",
        message: "Probing part framing at 1.00×…",
      },
      onCancel: () => { cancelled += 1; },
    });

    assert.equal(banner.hidden, false);
    assert.ok(banner.className.includes("tone-live"));
    assert.equal(banner.byTestId("prescan-banner-message").textContent, "Probing part framing at 1.00×…");
    const cancelBtn = banner.byTestId("prescan-cancel-btn");
    assert.ok(cancelBtn);
    cancelBtn.click();
    assert.equal(cancelled, 1);
  });

  it("renders awaiting_part_removal with Part Removed, Override Skip, and Cancel callbacks", () => {
    const doc = createStrictFakeDom();
    const banner = doc.createElement("div");
    const events = [];

    renderPrescanSetupBanner(doc, banner, {
      prescanSetup: {
        status: "awaiting_part_removal",
        calibration_request: {
          reason: "2.42× zoom hides ArUco mat.",
          allow_override: true,
        },
        recommended_plan: { zoom_factor: 2.42, focus_mode: "manual", focus_position: 0.52, torch: false, auto_torch: true },
      },
      onPartRemoved: () => events.push("part_removed"),
      onOverrideSkip: () => events.push("override_skip"),
      onCancel: () => events.push("cancel"),
    });

    assert.equal(banner.hidden, false);
    assert.ok(banner.className.includes("tone-warn"));
    assert.equal(banner.byTestId("prescan-banner-message").textContent, "2.42× zoom hides ArUco mat.");
    assert.ok(banner.byTestId("prescan-optics-chips").textContent.includes("Zoom 2.42×"));

    banner.byTestId("prescan-part-removed-btn").click();
    banner.byTestId("prescan-override-skip-btn").click();
    banner.byTestId("prescan-cancel-btn").click();
    assert.deepEqual(events, ["part_removed", "override_skip", "cancel"]);

    // When allow_override is false, Override button is omitted
    renderPrescanSetupBanner(doc, banner, {
      prescanSetup: {
        status: "awaiting_part_removal",
        calibration_request: { reason: "Calibration required", allow_override: false },
      },
    });
    assert.equal(banner.byTestId("prescan-override-skip-btn"), null);
  });

  it("renders awaiting_part_replace with Start Scan callback and ready state with locked chips", () => {
    const doc = createStrictFakeDom();
    const banner = doc.createElement("div");
    let replaced = 0;

    renderPrescanSetupBanner(doc, banner, {
      prescanSetup: {
        status: "awaiting_part_replace",
        message: "Scale calibrated — place part back.",
        recommended_plan: { zoom_factor: 1.75, focus_mode: "manual", focus_position: 0.48, torch: true },
      },
      onPartReplaced: () => { replaced += 1; },
    });

    assert.equal(banner.hidden, false);
    assert.ok(banner.className.includes("tone-plan"));
    banner.byTestId("prescan-part-replaced-btn").click();
    assert.equal(replaced, 1);

    renderPrescanSetupBanner(doc, banner, {
      prescanSetup: {
        status: "ready",
        message: "Locked optics ready.",
        applied_plan: { zoom_factor: 1.75, focus_mode: "manual", focus_position: 0.48, torch: false, auto_torch: false },
      },
    });
    assert.equal(banner.hidden, false);
    assert.ok(banner.className.includes("tone-ok"));
    assert.ok(banner.byTestId("prescan-optics-chips").textContent.includes("Zoom 1.75×"));
    assert.equal(banner.byTestId("prescan-cancel-btn"), null);
  });

  it("renders awaiting_agent state, active AI provider/model badge, and agent summary", () => {
    const doc = createStrictFakeDom();
    const banner = doc.createElement("div");
    let cancelled = 0;

    renderPrescanSetupBanner(doc, banner, {
      prescanSetup: {
        status: "awaiting_agent",
        ai_provider: "external_agent",
        ai_model: "external-mcp-agent",
        message: "Waiting for your External MCP Agent…",
        agent_summary: "Probed 1.0× and chose 1.73×.",
      },
      onCancel: () => { cancelled += 1; },
    });

    assert.equal(banner.hidden, false);
    assert.ok(banner.className.includes("tone-plan"));
    assert.equal(banner.byTestId("prescan-banner-title").textContent, "AI Pre-Scan Setup — Waiting for MCP Agent");
    assert.equal(banner.byTestId("prescan-agent-badge").textContent, "external_agent · external-mcp-agent");
    assert.equal(banner.byTestId("prescan-agent-summary").textContent, "Probed 1.0× and chose 1.73×.");
    banner.byTestId("prescan-cancel-btn").click();
    assert.equal(cancelled, 1);
  });

  it("renders Agent Chat button callback and live continuous optics chips while probing", () => {
    const doc = createStrictFakeDom();
    const banner = doc.createElement("div");
    let opened = 0;

    renderPrescanSetupBanner(doc, banner, {
      prescanSetup: {
        status: "probing",
        message: "Probing 0.65×…",
        live_optics: { zoom_factor: 0.65, focus_mode: "auto", torch: false },
      },
      onOpenChat: () => { opened += 1; },
      onCancel: () => {},
    });

    assert.ok(banner.byTestId("prescan-optics-chips").textContent.includes("Zoom 0.65×"));
    const chatBtn = banner.byTestId("prescan-open-chat-btn");
    assert.ok(chatBtn);
    chatBtn.click();
    assert.equal(opened, 1);
  });
});
