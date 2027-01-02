// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it } from "node:test";
import assert from "node:assert/strict";

import { createStudioShell } from "../../frontend/assets/js/studio_shell.js";

class FakeEl {
  constructor(tag, doc, id = "") {
    this.tagName = String(tag).toUpperCase();
    this.ownerDocument = doc;
    this.id = id;
    this.dataset = {};
    this.attributes = {};
    this.children = [];
    this.listeners = new Map();
    this.className = "";
    this.hidden = false;
    this.disabled = false;
    this.text = "";
    this.style = { setProperty() {} };
  }
  set innerHTML(_v) {
    throw new Error("innerHTML is forbidden in studio_shell.js");
  }
  get classList() {
    const el = this;
    const all = () => new Set(el.className.split(/\s+/).filter(Boolean));
    const save = (s) => { el.className = [...s].join(" "); };
    return {
      add: (c) => save(all().add(c)),
      remove: (c) => { const s = all(); s.delete(c); save(s); },
      contains: (c) => all().has(c),
      toggle: (c, on = !all().has(c)) => { const s = all(); if (on) s.add(c); else s.delete(c); save(s); return on; },
    };
  }
  get textContent() { return this.text + this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this.text = String(v); this.children = []; }
  setAttribute(k, v) { this.attributes[k] = String(v); if (k === "class") this.className = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  appendChild(k) {
    if (k.parentElement) k.parentElement.children = k.parentElement.children.filter((c) => c !== k);
    k.parentElement = this;
    this.children.push(k);
    return k;
  }
  removeChild(k) {
    this.children = this.children.filter((c) => c !== k);
    k.parentElement = null;
  }
  remove() {
    if (this.parentElement) this.parentElement.removeChild(this);
  }
  replaceChildren(...kids) {
    for (const c of this.children) c.parentElement = null;
    this.children = [];
    for (const k of kids) this.appendChild(k);
  }
  addEventListener(type, fn) { this.listeners.set(type, [...(this.listeners.get(type) || []), fn]); }
  querySelectorAll(sel) {
    const m = sel.match(/^button\[data-zoom\]$/);
    if (m) return this.children.filter((c) => c.tagName === "BUTTON" && "zoom" in c.dataset);
    return [];
  }
}

function makeFakeStudioDoc() {
  const byId = new Map();
  const doc = {
    body: null,
    createElement: (tag) => new FakeEl(tag, doc),
    getElementById: (id) => byId.get(id) || null,
    querySelectorAll: () => [],
    querySelector: () => null,
    addEventListener: () => {},
  };
  doc.body = new FakeEl("body", doc);
  for (const [id, tag] of [
    ["studioPhonePipDot", "span"],
    ["studioPhonePipMeta", "span"],
    ["studioPhonePipZoomBadge", "span"],
    ["btnPipTorch", "button"],
    ["btnRemoteTorch", "button"],
    ["pipZoomGroup", "div"],
    ["btnPipFocusPlatter", "button"],
    ["btnRemoteFocusPlatter", "button"],
    ["studioPhonePipLockBadge", "span"],
  ]) {
    byId.set(id, new FakeEl(tag, doc, id));
  }
  return { doc, byId };
}

describe("studio_shell PiP continuous AI zoom readout", () => {
  it("shows AI 0.65× and custom readout pill without falsely pressing 1×, then snaps cleanly on exact stops", () => {
    const { doc, byId } = makeFakeStudioDoc();
    const win = { innerWidth: 1440, innerHeight: 900, addEventListener: () => {}, localStorage: { getItem: () => null, setItem: () => {} } };
    const shell = createStudioShell({ doc, win, callbacks: {} });

    // Intermediate continuous AI zoom (0.65×)
    shell.updateState({
      session: { id: "s1", prescan_setup: { status: "probing" } },
      devices: [{ role: "single", transport: "usb", battery_pct: 84, zoom_factor: 0.65, zoom_stops: [0.5, 1, 2, 4] }],
      remoteZoomFactor: 0.65,
      remoteZoomStops: [0.5, 1, 2, 4],
      remoteZoomSource: "ai_prescan_probe",
    });

    const zoomBadge = byId.get("studioPhonePipZoomBadge");
    assert.equal(zoomBadge.hidden, false);
    assert.equal(zoomBadge.textContent, "AI 0.65×");
    assert.equal(zoomBadge.dataset.source, "ai");
    assert.match(byId.get("studioPhonePipMeta").textContent, /USB · 0\.65× · 🔋 84%/);

    const pipGroup = byId.get("pipZoomGroup");
    const buttons = pipGroup.querySelectorAll("button[data-zoom]");
    assert.equal(buttons.length, 4);
    assert.ok(buttons.every((b) => b.getAttribute("aria-pressed") === "false"), "No discrete stop should be falsely pressed for 0.65×");
    const pill = pipGroup.children.find((c) => c.getAttribute("data-testid") === "pip-zoom-live-readout");
    assert.ok(pill);
    assert.equal(pill.textContent, "0.65×");

    // Intermediate continuous zoom 1.73× updates pill cleanly
    shell.updateState({
      session: { id: "s1", prescan_setup: { status: "probing" } },
      devices: [{ role: "single", transport: "usb", battery_pct: 84, zoom_factor: 1.73, zoom_stops: [0.5, 1, 2, 4] }],
      remoteZoomFactor: 1.73,
      remoteZoomStops: [0.5, 1, 2, 4],
      remoteZoomSource: "ai_prescan_probe",
    });
    assert.equal(zoomBadge.textContent, "AI 1.73×");
    assert.equal(pipGroup.children.find((c) => c.getAttribute("data-testid") === "pip-zoom-live-readout").textContent, "1.73×");

    // Exact stop (0.5×) presses 0.5× button and removes custom pill
    shell.updateState({
      session: { id: "s1", prescan_setup: { status: "ready" } },
      devices: [{ role: "single", transport: "usb", battery_pct: 84, zoom_factor: 0.5, zoom_stops: [0.5, 1, 2, 4] }],
      remoteZoomFactor: 0.5,
      remoteZoomStops: [0.5, 1, 2, 4],
      remoteZoomSource: "ai_prescan_locked",
    });
    assert.equal(zoomBadge.textContent, "AI 0.5×");
    assert.equal(pipGroup.children.find((c) => c.getAttribute("data-testid") === "pip-zoom-live-readout"), undefined);
    const halfBtn = buttons.find((b) => Number(b.dataset.zoom) === 0.5);
    assert.equal(halfBtn.getAttribute("aria-pressed"), "true");

    // Manual 2.0× removes AI prefix and marks source manual
    shell.updateState({
      session: { id: "s1", prescan_setup: { status: "idle" } },
      devices: [{ role: "single", transport: "usb", battery_pct: 84, zoom_factor: 2.0, zoom_stops: [0.5, 1, 2, 4] }],
      remoteZoomFactor: 2.0,
      remoteZoomStops: [0.5, 1, 2, 4],
      remoteZoomSource: "manual",
    });
    assert.equal(zoomBadge.textContent, "2.0×");
    assert.equal(zoomBadge.dataset.source, "manual");
    const twoBtn = buttons.find((b) => Number(b.dataset.zoom) === 2.0);
    assert.equal(twoBtn.getAttribute("aria-pressed"), "true");

    // auto_scan with prescan_optics_plan keeps AI accent
    shell.updateState({
      session: { id: "s1", prescan_setup: { status: "ready" }, auto_pipeline: { prescan_optics_plan: { zoom_factor: 2.0 } } },
      devices: [{ role: "single", transport: "usb", battery_pct: 84, zoom_factor: 2.0, zoom_stops: [0.5, 1, 2, 4] }],
      remoteZoomFactor: 2.0,
      remoteZoomStops: [0.5, 1, 2, 4],
      remoteZoomSource: "auto_scan",
    });
    assert.equal(zoomBadge.textContent, "AI 2.0×");
    assert.equal(zoomBadge.dataset.source, "ai");

    // Disconnected phone with no remoteZoomFactor does not highlight 1×
    shell.updateState({
      session: { id: "s1" },
      devices: [],
      remoteZoomFactor: null,
      remoteZoomStops: [0.5, 1, 2, 4],
      remoteZoomSource: "manual",
    });
    assert.ok(buttons.every((b) => b.getAttribute("aria-pressed") === "false"));
    assert.ok(buttons.every((b) => b.disabled === true));
  });
});
