// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Persistent 3D stage, 3D pins and Stage 1 setup of the 4-stage studio.
 *
 * The viewport tests run the real vendored Three.js; only WebGLRenderer is replaced, by one that notes what the
 * scene held at every render() call. A cleared model that is still on the canvas shows up as a stale last frame.
 */
import { before, describe, it } from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";

import {
  PIN_LIFT_PX,
  computePinBadgePosition,
  computePinPopoverLayout,
  createPinManager,
  markAsPlainNote,
} from "../../frontend/assets/js/pin_manager.js";
import {
  MANUAL_ARM_SHOTS,
  SCAN_RECIPES,
  isProjectEmpty,
  scanQualityOptions,
  summarizeSetup,
} from "../../frontend/assets/js/setup_panel.js";
import { describeAgentPhase, pickAgentRenders, stageToCanonicalTab } from "../../frontend/assets/js/studio_shell.js";
import { createStageView } from "../../frontend/assets/js/stage_view.js";
import { createRigCalWizardController } from "../../frontend/assets/js/rig_cal_wizard.js";

const VENDOR = new URL("../../frontend/assets/vendor/three/", import.meta.url).href;

/** A small DOM: enough of it for the pins, the wizard and the viewport, with raw HTML forbidden. */
class FakeElement {
  constructor(tag, doc) {
    this.tagName = String(tag).toUpperCase();
    this.ownerDocument = doc;
    this.dataset = {};
    this.attributes = {};
    this.children = [];
    this.listeners = new Map();
    this.className = "";
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this.text = "";
    this.rect = { width: 0, height: 0, left: 0, top: 0 };
    this.style = { setProperty() {} };
  }
  set innerHTML(_v) { throw new Error("innerHTML is not allowed"); }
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
  get firstChild() { return this.children[0] || null; }
  setAttribute(k, v) { this.attributes[k] = String(v); if (k === "class") this.className = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  hasAttribute(k) { return k in this.attributes; }
  add(...kids) {
    for (const k of kids) {
      const node = typeof k === "string" ? Object.assign(new FakeElement("#text"), { text: k }) : k;
      if (node.tagName === "#FRAGMENT") { this.add(...node.children.slice()); continue; }
      if (node.parentElement) node.parentElement.children = node.parentElement.children.filter((c) => c !== node);
      node.parentElement = this;
      this.children.push(node);
    }
  }
  appendChild(k) { this.add(k); return k; }
  append(...kids) { this.add(...kids); }
  prepend(k) { this.add(k); this.children.unshift(this.children.pop()); }
  insertBefore(k, ref) {
    this.add(k);
    this.children.pop();
    const at = ref ? this.children.indexOf(ref) : -1;
    this.children.splice(at < 0 ? this.children.length : at, 0, k);
  }
  replaceChildren(...kids) { for (const c of this.children) c.parentElement = null; this.children = []; this.add(...kids); }
  addEventListener(type, fn) { this.listeners.set(type, [...(this.listeners.get(type) || []), fn]); }
  removeEventListener() {}
  fire(type) { for (const fn of this.listeners.get(type) || []) fn({ type, target: this, stopPropagation() {}, preventDefault() {} }); }
  click() { this.fire("click"); }
  focus() {}
  getBoundingClientRect() { return this.rect; }
  get clientWidth() { return this.rect.width; }
  get clientHeight() { return this.rect.height; }
  getRootNode() { return this.ownerDocument || this; }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
  querySelectorAll(sel) {
    return this.all().filter((el) => sel.startsWith(".")
      ? el.classList.contains(sel.slice(1))
      : sel.startsWith("#") ? el.id === sel.slice(1) : el.tagName === sel.toUpperCase());
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  testId(id) { return this.all().find((el) => el.getAttribute("data-testid") === id) || null; }
}

function fakeDocument(ids = []) {
  const doc = new FakeElement("document");
  doc.body = new FakeElement("body", doc);
  doc.appendChild(doc.body);
  doc.createElement = (tag) => new FakeElement(tag, doc);
  doc.createElementNS = (_ns, tag) => new FakeElement(tag, doc);
  doc.createDocumentFragment = () => new FakeElement("#fragment", doc);
  doc.getElementById = (id) => doc.all().find((el) => el.id === id) || null;
  for (const id of ids) doc.body.appendChild(Object.assign(doc.createElement("div"), { id }));
  return doc;
}

describe("viewport3d.js clear()", () => {
  let THREE;
  let viewport3d;
  const frames = []; // what the scene held at each renderer.render() call

  /** OSMB buffer of a 20 mm tetrahedron, the format of the fast viewport and live-mesh endpoints. */
  function osmb() {
    const v = [0, 0, 0, 20, 0, 0, 0, 20, 0, 0, 0, 20];
    const f = [0, 2, 1, 0, 1, 3, 0, 3, 2, 1, 2, 3];
    const buf = new ArrayBuffer(36 + v.length * 4 + f.length * 4);
    new Uint8Array(buf).set([0x4f, 0x53, 0x4d, 0x42]);
    const dv = new DataView(buf);
    dv.setUint32(4, 4, true);
    dv.setUint32(8, 4, true);
    [0, 0, 0, 20, 20, 20].forEach((n, i) => dv.setFloat32(12 + i * 4, n, true));
    v.forEach((n, i) => dv.setFloat32(36 + i * 4, n, true));
    f.forEach((n, i) => dv.setUint32(36 + v.length * 4 + i * 4, n, true));
    return buf;
  }

  /** Every visible thing that belongs to a project: models, overlays, live preview and camera markers. */
  function projectObjects(scene) {
    const found = [];
    scene.traverse((o) => {
      if (!o.isMesh && !o.isLine) return;
      if (o.type === "GridHelper" || o.geometry?.type === "RingGeometry") return; // grid and snap reticle
      if (!o.visible || (o.isInstancedMesh && o.count === 0)) return;
      found.push(o);
    });
    return found;
  }

  before(async () => {
    const shim = `
      export * from ${JSON.stringify(`${VENDOR}three.module.min.js`)};
      export class WebGLRenderer {
        constructor() { this.domElement = document.createElement("canvas"); this.domElement.rect = { width: 800, height: 400, left: 0, top: 0 }; this.shadowMap = {}; }
        setPixelRatio() {}
        setSize() {}
        render(scene, camera) { globalThis.__onRender?.(scene, camera); }
      }`;
    const shimUrl = `data:text/javascript,${encodeURIComponent(shim)}`;
    register(`data:text/javascript,${encodeURIComponent(`
      export async function resolve(spec, ctx, next) {
        if (spec === "three") return { url: ${JSON.stringify(shimUrl)}, shortCircuit: true };
        if (spec.startsWith("three/addons/")) return next(${JSON.stringify(`${VENDOR}addons/`)} + spec.slice(13), ctx);
        return next(spec, ctx);
      }`)}`);

    const doc = fakeDocument(["vp", "status", "readout", "measure", "clearBtn", "empty"]);
    doc.getElementById("vp").rect = { width: 800, height: 400, left: 0, top: 0 };
    Object.assign(globalThis, {
      document: doc,
      window: { devicePixelRatio: 1 },
      location: { origin: "http://127.0.0.1", href: "http://127.0.0.1/" },
      ResizeObserver: class { observe() {} },
      fetch: async () => new Response(osmb(), { status: 200 }),
    });
    viewport3d = await import("../../frontend/assets/js/viewport3d.js");
    ({ THREE } = await viewport3d.loadThreeModules());
    globalThis.__onRender = (scene, camera) => frames.push({
      objects: projectObjects(scene).length,
      camera: camera.position.toArray(),
    });
  });

  function openViewport() {
    const vp = viewport3d.createOrbit3DViewport({
      containerId: "vp", statusId: "status", readoutId: "readout", measureBtnId: "measure", clearBtnId: "clearBtn",
      emptyOverlayId: "empty", meshColor: 0xffffff, emptyStatus: "No model yet", measureHint: "",
      stlToViewMatrixFn: () => [1, 0, 0, 0, 0, 0, -1, 0, 0, 1, 0, 0, 0, 0, 0, 1],
      toastFn: () => {},
    });
    vp.init();
    return vp;
  }

  async function loadModel(vp, name) {
    vp.load(`/api/sessions/s1/artifacts/${name}.stl`);
    for (let i = 0; i < 100 && !vp.stage().mesh; i += 1) await new Promise((r) => setTimeout(r, 5));
    assert.ok(vp.stage().mesh, "the model loads");
  }

  it("removes every mesh, overlay and camera marker, resets the view and draws the empty scene last", async () => {
    const vp = openViewport();
    const { scene, camera, controls } = vp.stage();
    assert.ok(vp.updateLiveMesh(osmb(), { stage: "preview" }), "live preview shown");
    assert.ok(vp.addCameraFrustum({ turntable_deg: 40 }) > 0, "camera marker shown");
    await loadModel(vp, "part");
    vp.setHeatmapData({ vertices: new Float32Array([0, 0, 0, 20, 0, 0, 0, 20, 0]), indices: new Uint32Array([0, 1, 2]), values: new Float32Array([0, 0.2, 0.4]) });
    assert.equal(await vp.setScanGhost("/api/sessions/s1/artifacts/scan.stl"), true);
    vp.setSectionPlane("x", 0.5);
    camera.position.set(5, 6, 7);
    controls.target.set(1, 2, 3);
    assert.ok(projectObjects(scene).length >= 3, "the project is on screen");
    assert.ok(vp.isHeatmapActive() && vp.hasScanGhost());

    frames.length = 0;
    vp.clear();

    assert.deepEqual(projectObjects(scene), [], "nothing of the project is left in the scene");
    assert.equal(vp.hasMesh() || vp.hasScanGhost() || vp.isHeatmapActive() || vp.hasLiveMesh(), false);
    assert.equal(vp.stage().mesh, null);
    assert.equal(vp.shownKey(), null);
    assert.equal(vp.stage().stlToView, null);
    assert.ok(frames.length > 0, "clear() draws a frame itself");
    const last = frames.at(-1);
    assert.equal(last.objects, 0, "the last frame was drawn after everything was removed");
    const near = (got, want, what) => got.forEach((n, i) => assert.ok(Math.abs(n - want[i]) < 1e-6, `${what}: ${got}`));
    near(last.camera, viewport3d.DEFAULT_CAMERA_POSITION, "camera");
    near(controls.target.toArray(), viewport3d.DEFAULT_CAMERA_TARGET, "target");
    assert.equal(document.getElementById("empty").style.display, "flex");
    assert.equal(document.getElementById("status").textContent, "No model yet");
  });

  it("turns section clipping off, so the next project's heatmap is not cut", () => {
    const vp = openViewport();
    const heat = { vertices: new Float32Array([0, 0, 0, 20, 0, 0, 0, 20, 0]), indices: new Uint32Array([0, 1, 2]), values: new Float32Array([0, 0.2, 0.4]) };
    const clipOf = () => {
      let planes = null;
      vp.stage().scene.traverse((o) => { if (o.isMesh && o.material?.vertexColors) planes = o.material.clippingPlanes; });
      return planes || [];
    };
    vp.setHeatmapData(heat);
    vp.setSectionPlane("y", 0.4);
    assert.equal(clipOf().length, 1);
    vp.clear();
    vp.setHeatmapData(heat);
    assert.equal(clipOf().length, 0);
  });

  it("drops a model that was still loading when the project changed", async () => {
    const vp = openViewport();
    let answer;
    const realFetch = globalThis.fetch;
    globalThis.fetch = () => new Promise((resolve) => { answer = () => resolve(new Response(osmb(), { status: 200 })); });
    vp.load("/api/sessions/old/artifacts/slow.stl");
    await new Promise((r) => setTimeout(r, 5));
    vp.clear();
    answer();
    await new Promise((r) => setTimeout(r, 20));
    globalThis.fetch = realFetch;
    assert.equal(vp.stage().mesh, null);
    assert.deepEqual(projectObjects(vp.stage().scene), []);
  });

  it("removeMesh, clearHeatmap, clearScanGhost and clearChanges each draw the scene without their object", async () => {
    const vp = openViewport();
    await loadModel(vp, "other");
    await vp.setScanGhost("/api/sessions/s1/artifacts/scan.stl");
    for (const [name, gone] of [["clearScanGhost", () => !vp.hasScanGhost()], ["removeMesh", () => !vp.stage().mesh]]) {
      frames.length = 0;
      vp[name]();
      assert.ok(gone(), name);
      assert.equal(frames.at(-1)?.objects, projectObjects(vp.stage().scene).length, `${name} renders after the removal`);
    }
    vp.setHeatmapData({ vertices: new Float32Array([0, 0, 0, 20, 0, 0, 0, 20, 0]), indices: new Uint32Array([0, 1, 2]), values: new Float32Array([0, 0, 0]) });
    frames.length = 0;
    vp.clearHeatmap();
    assert.equal(frames.at(-1)?.objects, 0);
    frames.length = 0;
    vp.clearChanges();
    assert.ok(frames.length > 0);
    assert.ok(THREE.REVISION);
  });
});

describe("pin_manager.js placement", () => {
  const hits = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
  const around = (x, y, r) => ({ left: x - r, right: x + r, top: y - r, bottom: y + r });

  it("lifts the badge 24-30 px off the surface point and keeps it inside the stage", () => {
    assert.ok(PIN_LIFT_PX >= 24 && PIN_LIFT_PX <= 30);
    const mid = computePinBadgePosition(400, 200, 1400, 336);
    assert.equal(200 - mid.y, PIN_LIFT_PX);
    assert.ok(mid.x > 400);
    assert.ok(computePinBadgePosition(1395, 200, 1400, 336).x < 1395, "leans inward at the right edge");
    assert.ok(computePinBadgePosition(400, 10, 1400, 336).y > 10, "drops below at the top edge");
  });

  it("puts the note beside the pin, never over the surface point or the badge", () => {
    for (const [w, h] of [[1400, 336], [720, 400], [353, 336]]) {
      for (let x = 10; x < w; x += 23) {
        for (let y = 10; y < h; y += 19) {
          const badge = computePinBadgePosition(x, y, w, h);
          const box = computePinPopoverLayout({ anchorX: x, anchorY: y, badgeX: badge.x, badgeY: badge.y, stageW: w, stageH: h, popW: 300, popH: 190 });
          const pop = { left: box.left, top: box.top, right: box.left + box.width, bottom: box.top + box.maxHeight };
          assert.ok(!hits(pop, around(x, y, 4)), `covers the point at ${x},${y} on ${w}x${h}`);
          assert.ok(!hits(pop, around(badge.x, badge.y, 13)), `covers the badge at ${x},${y} on ${w}x${h}`);
          assert.ok(pop.left >= 0 && pop.right <= w + 1, `leaves the stage sideways at ${x},${y} on ${w}x${h}`);
          if (w >= 720) assert.ok(["left", "right"].includes(box.side), `goes to a side at ${x},${y} on ${w}x${h}`);
        }
      }
    }
  });
});

describe("pin_manager.js DOM", () => {
  function setup() {
    const doc = fakeDocument(["stage", "layer", "popover"]);
    const el = (id) => doc.getElementById(id);
    el("stage").rect = { width: 1000, height: 400, left: 0, top: 0 };
    Object.assign(el("popover"), { offsetWidth: 300, offsetHeight: 190 });
    const pins = createPinManager({
      stageEl: el("stage"), overlayEl: el("layer"), popoverEl: el("popover"), doc,
      getActiveViewport: () => ({ projectStlPoint: ([x, y]) => ({ x, y, visible: true, width: 1000, height: 400 }) }),
    });
    return { pins, layer: el("layer"), popover: el("popover") };
  }

  it("draws an anchor on the exact surface point, a 1.5 px leader line and a lifted numbered badge", () => {
    const { pins, layer } = setup();
    pins.addPin({ stlPoint: [300, 220, 5], note: "Widen bore" });
    pins.updateProjectedPositions();
    const anchor = layer.testId("pin-anchor-1");
    const leader = layer.testId("pin-leader-1");
    const badge = layer.testId("surface-pin-1");
    assert.ok(anchor && leader && badge);
    assert.equal(anchor.style.transform, "translate(297.0px, 217.0px)", "a 6 px dot centered on the point");
    assert.equal(leader.tagName, "LINE");
    assert.equal(leader.getAttribute("stroke-width"), "1.5");
    assert.deepEqual([leader.getAttribute("x1"), leader.getAttribute("y1")], ["300.0", "220.0"]);
    assert.equal(Number(leader.getAttribute("y1")) - Number(leader.getAttribute("y2")), PIN_LIFT_PX);
    assert.equal(badge.querySelector(".studio-pin-num").textContent, "1");
  });

  it("opens a plain, non-form note box that password managers leave alone, with a connector to the badge", () => {
    const { pins, layer, popover } = setup();
    const pin = pins.addPin({ stlPoint: [300, 220, 5] });
    assert.equal(popover.hidden, false);
    assert.equal(popover.dataset.side, "right");
    assert.notEqual(layer.testId("pin-popover-connector").style.display, "none");
    const note = popover.testId("pin-note-input");
    assert.equal(note.tagName, "TEXTAREA");
    assert.equal(popover.querySelector("form") || popover.querySelector("input"), null);
    for (const [k, v] of [["autocomplete", "off"], ["data-1p-ignore", "true"], ["data-lpignore", "true"], ["data-bwignore", "true"], ["data-form-type", "other"]]) {
      assert.equal(note.getAttribute(k), v, k);
    }
    for (const el of [popover, ...popover.all()]) {
      assert.doesNotMatch(`${el.id || ""} ${el.getAttribute("name") || ""}`, /user|login|pass|key|secret|email/i);
    }
    note.value = "Widen to 4.4 mm";
    note.fire("input");
    assert.equal(pins.getPins()[0].note, "Widen to 4.4 mm");
    pins.deletePin(pin.id);
    assert.equal(popover.hidden, true);
    assert.equal(layer.children.length, 0);
  });

  it("starts empty for a new project, and also when the same project is started over", () => {
    const { pins, layer } = setup();
    pins.setSession("a");
    pins.addPin({ stlPoint: [300, 220, 5] });
    pins.setSession("a");
    assert.equal(pins.getPins().length, 1, "a refresh of the open project keeps its pins");
    pins.setSession("a", { force: true });
    assert.equal(pins.getPins().length, 0);
    assert.equal(layer.children.length, 0);
    pins.addPin({ stlPoint: [300, 220, 5] });
    pins.setSession("b");
    assert.equal(pins.getPins().length, 0);
  });

  it("markAsPlainNote works on any text box", () => {
    const el = new FakeElement("textarea");
    markAsPlainNote(el);
    assert.equal(el.getAttribute("data-1p-ignore"), "true");
  });
});

describe("setup_panel.js", () => {
  it("offers whole-scan recipes with a motorized arm and photos per ring with a manual one", () => {
    assert.deepEqual(scanQualityOptions(false).map((o) => o.label), [
      "Fast 2-Ring · 36 shots",
      "High-Detail 4-Ring · 72 shots",
      "Ultra CAD 4-Ring · 96 shots",
      "Max Detail 5-Ring · 180 shots",
    ]);
    assert.deepEqual(scanQualityOptions(true).map((o) => o.value), ["12", "18", "24", "36"]);
    assert.equal(scanQualityOptions(false), SCAN_RECIPES);
    assert.equal(scanQualityOptions(true), MANUAL_ARM_SHOTS);
  });

  it("knows when a project can still be set up in place", () => {
    assert.equal(isProjectEmpty(null), true);
    assert.equal(isProjectEmpty({ id: "a", frames: [], reconstruction: { status: "idle" } }), true);
    assert.equal(isProjectEmpty({ id: "a", frames: [{}] }), false);
    assert.equal(isProjectEmpty({ id: "a", metrology: {} }), false);
    assert.equal(isProjectEmpty({ id: "a", reconstruction: { status: "running" } }), false);
  });

  it("sums the setup up in chips and leaves out what is not set", () => {
    const chips = summarizeSetup({ name: "Clamp", quality: "High-Detail · 72 shots", filament: "PETG", goal: "fit_dummy", notes: " Keep  the\nholes ", autopilot: true });
    assert.deepEqual(chips.map((c) => c.text), ["Clamp", "High-Detail · 72 shots", "PETG", "Fit Dummy", "Autopilot on", "Notes: Keep the holes"]);
  });

  it("labels the Stage 1 setup CTA as Save & Continue", async () => {
    const { readFileSync } = await import("node:fs");
    const html = readFileSync(new URL("../../frontend/index.html", import.meta.url), "utf8");
    assert.match(html, /id="btnS1CreateAndScan"[^>]*>Save &amp; Continue →<\/button>/);
  });
});

describe("studio_shell.js stage helpers", () => {
  it("maps 4 stages onto the 3 canonical tabs", () => {
    assert.deepEqual([1, 2, 3, 4].map(stageToCanonicalTab), ["scan", "cad-agent", "cad-agent", "extensions"]);
  });

  it("describes the agent's phase and picks before/after renders", () => {
    assert.deepEqual(describeAgentPhase({ status: "running", stage: "audit" }), { text: "Checking the fit", cls: "b-v", live: true });
    assert.equal(describeAgentPhase({ status: "completed", promoted: false }).text, "Draft held by QA");
    assert.equal(describeAgentPhase(null).live, false);
    const views = pickAgentRenders({ artifacts: [{ name: "rebuilt_cad_mm_views.png", url: "/b" }, { name: "scan_only_views.png", url: "/a" }, { name: "x.stl", url: "/c" }] });
    assert.deepEqual(views.map((v) => v.url), ["/a", "/b"]);
    assert.deepEqual(pickAgentRenders({}), []);
  });
});

describe("stage_view.js", () => {
  function setup() {
    const doc = fakeDocument();
    const make = (id, parent) => { const el = Object.assign(doc.createElement("div"), { id }); parent.appendChild(el); return el; };
    const host = make("studioStageHost", doc.body);
    const stage = make("studioStageViewportSlot", host);
    make("studioStagePhoneFrameHost", make("studioStagePhoneSlot", host));
    make("studioStagePhoneControls", doc.getElementById("studioStagePhoneSlot"));
    const pip = make("studioPhonePip", host);
    const pipStage = make("studioPhonePipStage", pip);
    const frame = make("studioLiveFrame", pipStage);
    make("btnStageMaximize", host);
    const calls = { resize: 0, pins: 0, live: [] };
    const viewport = { resize: () => { calls.resize += 1; } };
    const view = createStageView({
      doc, win: null, scanViewport: viewport, cadViewport: viewport,
      pinManager: { updateProjectedPositions: () => { calls.pins += 1; }, closePopover() {} },
      setLiveViewEnabled: (on) => calls.live.push(on),
    });
    return { doc, view, calls, host, stage, pip, pipStage, frame };
  }

  it("swaps the phone view and the 3D view, and refits both viewports and the pins each time", () => {
    const { view, calls, host, stage, pip, pipStage, frame, doc } = setup();
    view.setSwapped(true);
    assert.equal(view.isPipOpen(), true, "swapping opens the phone view");
    assert.deepEqual(calls.live, [true]);
    assert.equal(stage.parentElement, pipStage);
    assert.equal(frame.parentElement, doc.getElementById("studioStagePhoneFrameHost"));
    assert.deepEqual([calls.resize, calls.pins], [2, 1]);
    view.setSwapped(false);
    assert.equal(stage.parentElement, host);
    assert.equal(frame.parentElement, pipStage);
    assert.deepEqual([calls.resize, calls.pins], [4, 2]);
    view.setSwapped(true);
    view.setPipOpen(false);
    assert.equal(view.isSwapped(), true, "closing the 3D window leaves the phone view on the main stage");
    assert.equal(view.isPipOpen(), false);
    assert.equal(pip.hidden, true);
    assert.equal(frame.parentElement, doc.getElementById("studioStagePhoneFrameHost"));
    assert.deepEqual(calls.live, [true], "live stream stays active while phone view is on the main stage");
    view.setSwapped(false);
    assert.equal(view.isSwapped(), false);
    assert.equal(stage.parentElement, host);
    assert.deepEqual(calls.live, [true, false], "returning 3D view with PIP closed turns live stream off");
  });

  it("maximizes and restores, together with a swapped view", () => {
    const { view, calls, doc } = setup();
    view.setSwapped(true);
    const before = calls.resize;
    view.setMaximized(true);
    assert.equal(doc.body.classList.contains("stage-maximized"), true);
    assert.equal(doc.getElementById("btnStageMaximize").textContent, "⤡ Restore");
    assert.equal(calls.resize, before + 2);
    assert.equal(view.isSwapped(), true);
    view.setMaximized(false);
    assert.equal(doc.body.classList.contains("stage-maximized"), false);
    assert.equal(doc.getElementById("btnStageMaximize").textContent, "⤢ Maximize");
  });
});

describe("rig_cal_wizard.js live view", () => {
  it("mirrors the phone picture under a centering reticle and offers to connect when there is none", async () => {
    const doc = fakeDocument(["rigCalWizardModal"]);
    const previous = globalThis.document;
    globalThis.document = doc;
    try {
      const modal = doc.getElementById("rigCalWizardModal");
      const drawn = [];
      const live = { phoneConnected: false, streaming: false };
      const calls = [];
      const wizard = createRigCalWizardController({
        modalEl: modal,
        getLiveState: () => live,
        onTorch: () => calls.push("torch"),
        onFocusPlatter: () => calls.push("focus"),
        onConnectPhone: () => calls.push("connect"),
        onOpen: () => calls.push("open"),
        onClose: () => calls.push("close"),
      });
      wizard.open();
      const canvas = modal.testId("rig-cal-live-view");
      canvas.getContext = () => ({ drawImage: (...a) => drawn.push(a) });
      assert.equal(canvas.id, "rigCalLiveCanvas");
      assert.equal(modal.testId("rig-cal-reticle").querySelectorAll(".ring").length, 3);
      assert.match(modal.textContent, /Center platter in reticle/);
      const connect = modal.testId("rig-cal-connect-phone-btn");
      assert.equal(connect.textContent, "Connect iPhone in Rig & Defaults");
      assert.equal(connect.hidden || modal.testId("rig-cal-live-empty").hidden, false);
      connect.click();

      Object.assign(live, { phoneConnected: true, streaming: true, torchAvailable: true, focusSupported: true });
      wizard.syncLive();
      assert.equal(modal.testId("rig-cal-live-empty").hidden, true);
      assert.equal(wizard.drawLiveFrame({ width: 960, height: 720 }), true);
      assert.deepEqual([canvas.width, canvas.height, drawn.length], [960, 720, 1]);
      modal.testId("rig-cal-torch-btn").click();
      modal.testId("rig-cal-focus-btn").click();
      wizard.close();
      assert.equal(wizard.drawLiveFrame({ width: 960, height: 720 }), false, "no drawing while closed");
      assert.deepEqual(calls, ["open", "connect", "torch", "focus", "close"]);
    } finally {
      globalThis.document = previous;
    }
  });
});
