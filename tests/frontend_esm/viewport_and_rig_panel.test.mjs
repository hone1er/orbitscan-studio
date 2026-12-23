// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  reframeCameraSameAngle,
  computeCadModelAlignment,
} from "../../frontend/assets/js/viewport3d.js";

import {
  buildCapabilitiesPatch,
  togglePairedDeviceCapability,
  renderPairedDevicesList,
  stitchSummary,
  getUsbStatusMeta,
} from "../../frontend/assets/js/rig_panel.js";

function unitDir(pos, target) {
  const vx = pos[0] - target[0];
  const vy = pos[1] - target[1];
  const vz = pos[2] - target[2];
  const len = Math.hypot(vx, vy, vz);
  return { dir: [vx / len, vy / len, vz / len], dist: len };
}

function createFakeDom() {
  class FakeElement {
    constructor(tag) {
      this.tagName = String(tag).toUpperCase();
      this.className = "";
      this.dataset = {};
      this.style = { cssText: "" };
      this.attributes = Object.create(null);
      this.children = [];
      this._textContent = "";
      this._listeners = new Map();
      this.checked = false;
      this.disabled = false;
      this.type = "";
    }
    set innerHTML(_v) {
      throw new Error("innerHTML assignment forbidden in rig_panel tests");
    }
    get textContent() {
      if (this.children.length) return this.children.map((c) => c.textContent).join("");
      return this._textContent;
    }
    set textContent(v) {
      this.children = [];
      this._textContent = String(v ?? "");
    }
    setAttribute(k, v) {
      this.attributes[k] = String(v);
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
    async dispatchEventAsync(type) {
      const list = this._listeners.get(type) || [];
      for (const fn of list) await fn({ type, currentTarget: this, target: this });
    }
    querySelectorAll(pred) {
      const out = [];
      const walk = (node) => {
        if (pred(node)) out.push(node);
        for (const c of node.children || []) walk(c);
      };
      walk(this);
      return out;
    }
  }

  return {
    document: {
      createElement: (tag) => new FakeElement(tag),
    },
    FakeElement,
  };
}

describe("viewport3d.js", () => {
  it("reframeCameraSameAngle preserves exact unit viewing direction across 2x taillight scale jump and round-trips", () => {
    const smallSize = [260, 153, 195.5];
    const largeSize = [522, 401, 311];
    const startTarget = [0, smallSize[2] * 0.45, 0];
    const startPos = [310, 225, 290];

    const start = unitDir(startPos, startTarget);
    const up = reframeCameraSameAngle(startPos, startTarget, smallSize, largeSize);
    const upVec = unitDir(up.position, up.target);

    for (let i = 0; i < 3; i++) {
      assert.ok(Math.abs(upVec.dir[i] - start.dir[i]) < 1e-9, `dir[${i}] mismatch`);
    }
    assert.ok(Math.abs(upVec.dist - start.dist * (522 / 260)) < 1e-9);
    assert.deepEqual(up.target, [0, largeSize[2] * 0.45, 0]);

    const back = reframeCameraSameAngle(up.position, up.target, largeSize, smallSize);
    const backVec = unitDir(back.position, back.target);
    for (let i = 0; i < 3; i++) {
      assert.ok(Math.abs(backVec.dir[i] - start.dir[i]) < 1e-9, `round-trip dir[${i}] mismatch`);
      assert.ok(Math.abs(back.position[i] - startPos[i]) < 1e-9, `round-trip pos[${i}] mismatch`);
    }
    assert.ok(Math.abs(backVec.dist - start.dist) < 1e-9);
  });

  it("reframeCameraSameAngle uses safe finite fallback on zero distance", () => {
    const size = [100, 50, 80];
    const out = reframeCameraSameAngle([10, 20, 30], [10, 20, 30], [40, 40, 40], size);
    assert.equal(out.position.every(Number.isFinite), true);
    assert.equal(out.target.every(Number.isFinite), true);
    assert.ok(Math.abs(out.position[0] - 100 * 1.45) < 1e-9);
    assert.ok(Math.abs(out.position[1] - 100 * 1.15) < 1e-9);
    assert.ok(Math.abs(out.position[2] - 100 * 1.45) < 1e-9);
    assert.deepEqual(out.target, [0, 80 * 0.45, 0]);
  });

  it("computeCadModelAlignment handles same_scale true/false and legacy FAIL/PASS transforms", () => {
    const id4 = [
      [1, 0, 0, 0],
      [0, 1, 0, 0],
      [0, 0, 1, 0],
      [0, 0, 0, 1],
    ];
    const rot4 = [
      [0, -1, 0, 0],
      [1, 0, 0, 0],
      [0, 0, 1, 0],
      [0, 0, 0, 1],
    ];
    const matrixOps = {
      parseRigid4x4: (m) => (Array.isArray(m) && m.length === 4 ? m : null),
      invertRigid4x4: (m) => ({ inverted: m }),
      rowMajorToColMajor: (m) => ({ colMajor: m }),
    };

    const sameScale = computeCadModelAlignment(
      { view_alignment: { same_scale: true, scan_to_cad_rigid: id4, scan_to_cad_rotation: rot4 } },
      null,
      matrixOps
    );
    assert.equal(sameScale.alignedPair, true);
    assert.equal(sameScale.keepCamera, true);
    assert.equal(sameScale.keepAngle, false);
    assert.equal(sameScale.needsViewAlignmentFetch, false);
    assert.deepEqual(sameScale.scanToCadColMajor, { colMajor: id4 });

    const diffScale = computeCadModelAlignment(
      { view_alignment: { same_scale: false, scan_to_cad_rigid: id4, scan_to_cad_rotation: rot4 } },
      null,
      matrixOps
    );
    assert.equal(diffScale.alignedPair, false);
    assert.equal(diffScale.keepCamera, false);
    assert.equal(diffScale.keepAngle, true);
    assert.equal(diffScale.needsViewAlignmentFetch, false);
    assert.deepEqual(diffScale.scanToCadColMajor, { colMajor: rot4 });

    const legacyFail = computeCadModelAlignment(
      { grade: "FAIL", cad_to_scan_transform: id4 },
      null,
      matrixOps
    );
    assert.equal(legacyFail.scanToCadColMajor, null);
    assert.equal(legacyFail.alignedPair, false);
    assert.equal(legacyFail.keepAngle, true);
    assert.equal(legacyFail.needsViewAlignmentFetch, true);

    const legacyPass = computeCadModelAlignment(
      { grade: "PASS", cad_to_scan_transform: id4 },
      null,
      matrixOps
    );
    assert.equal(legacyPass.alignedPair, true);
    assert.equal(legacyPass.keepCamera, true);
    assert.equal(legacyPass.keepAngle, false);
    assert.deepEqual(legacyPass.scanToCadColMajor, { colMajor: { inverted: id4 } });
  });
});

describe("rig_panel.js", () => {
  it("buildCapabilitiesPatch returns exact { allow_cad_exec: boolean } payload", () => {
    assert.deepEqual(buildCapabilitiesPatch(true), { allow_cad_exec: true });
    assert.deepEqual(buildCapabilitiesPatch(false), { allow_cad_exec: false });
    assert.deepEqual(buildCapabilitiesPatch(1), { allow_cad_exec: true });
    assert.deepEqual(buildCapabilitiesPatch(0), { allow_cad_exec: false });
  });

  it("togglePairedDeviceCapability sends PATCH with exact JSON body and handles 200/401/403/network", async () => {
    const calls = [];
    const ok = await togglePairedDeviceCapability({
      deviceId: "dev/1",
      allowCadExec: false,
      fetcher: async (url, init) => {
        calls.push({ url, init });
        return { ok: true, status: 200, json: async () => ({ capabilities: { allow_cad_exec: false } }) };
      },
    });
    assert.equal(ok.ok, true);
    assert.equal(ok.allow_cad_exec, false);
    assert.equal(calls[0].url, "/api/pairing/devices/dev%2F1/capabilities");
    assert.equal(calls[0].init.method, "PATCH");
    assert.deepEqual(JSON.parse(calls[0].init.body), { allow_cad_exec: false });

    const unauth = await togglePairedDeviceCapability({
      deviceId: "dev-1",
      allowCadExec: true,
      fetcher: async () => ({ ok: false, status: 401, json: async () => ({ detail: "Unauthorized" }) }),
    });
    assert.equal(unauth.ok, false);
    assert.equal(unauth.status, 401);
    assert.match(unauth.error, /Master sign-in required/);

    const forbidden = await togglePairedDeviceCapability({
      deviceId: "dev-1",
      allowCadExec: true,
      fetcher: async () => ({ ok: false, status: 403, json: async () => ({ detail: "Forbidden" }) }),
    });
    assert.equal(forbidden.ok, false);
    assert.equal(forbidden.status, 403);
    assert.match(forbidden.error, /Master sign-in required/);

    const netErr = await togglePairedDeviceCapability({
      deviceId: "dev-1",
      allowCadExec: true,
      fetcher: async () => {
        throw new Error("socket hang up");
      },
    });
    assert.equal(netErr.ok, false);
    assert.equal(netErr.status, 0);
    assert.equal(netErr.error, "socket hang up");
  });

  it("renderPairedDevicesList renders accessible role=switch, reverts & toasts on 403, and avoids XSS", async () => {
    const prevDoc = globalThis.document;
    const dom = createFakeDom();
    globalThis.document = dom.document;
    try {
      const container = dom.document.createElement("div");
      const toasts = [];
      const xssName = "<script>alert(1)</script>";

      renderPairedDevicesList(
        container,
        [{ device_id: "d1", device_name: xssName, created_at: "2026-12-23", allow_cad_exec: true }],
        {
          fetcher: async () => ({ ok: false, status: 403, json: async () => ({ detail: "Forbidden" }) }),
          toastFn: (...args) => toasts.push(args),
        }
      );

      const names = container.querySelectorAll((n) => n.className === "paired-device-name");
      assert.equal(names.length, 1);
      assert.equal(names[0].textContent, xssName);

      const [chk] = container.querySelectorAll((n) => n.className === "paired-cad-exec-checkbox");
      assert.ok(chk);
      assert.equal(chk.getAttribute("role"), "switch");
      assert.equal(chk.getAttribute("aria-checked"), "true");
      assert.equal(chk.getAttribute("aria-label"), `Allow CAD runs for ${xssName}`);

      // Simulate toggling off -> server returns 403 -> checkbox reverts to true and toasts warn
      chk.checked = false;
      await chk.dispatchEventAsync("change");

      assert.equal(chk.checked, true);
      assert.equal(chk.getAttribute("aria-checked"), "true");
      assert.equal(chk.disabled, false);
      assert.equal(toasts.length, 1);
      assert.equal(toasts[0][2], "warn");
    } finally {
      if (prevDoc === undefined) delete globalThis.document;
      else globalThis.document = prevDoc;
    }
  });

  it("stitchSummary formats metrics and warnings cleanly", () => {
    const clean = stitchSummary({
      merge_method: "screened_poisson_blend",
      icp_rms_mm: 0.14,
      p90_error_mm: 0.31,
      fit_quality: "good",
      scale_factor: 1.008,
      stray_components_removed: 2,
      dimensions_mm: { x: 40, y: 30, z: 20 },
      is_watertight: true,
      fit_warning: false,
    });
    assert.match(clean.text, /Seamless 360° Blend/);
    assert.match(clean.text, /ICP RMS ±0\.14 mm/);
    assert.match(clean.text, /p90 0\.31 mm/);
    assert.match(clean.text, /Scale 1\.008×/);
    assert.match(clean.text, /2 stray pieces removed/);
    assert.match(clean.text, /40×30×20 mm/);
    assert.match(clean.text, /Watertight/);
    assert.equal(clean.warning, "");

    const warned = stitchSummary({
      merge_method: "union",
      is_watertight: false,
      fit_warning: true,
      warnings: ["Low overlap detected."],
    });
    assert.match(warned.text, /Open/);
    assert.equal(warned.warning, "⚠ Low overlap detected.");
  });

  it("getUsbStatusMeta reports active USB-C, waiting-for-trust, and disconnected states safely", () => {
    const active = getUsbStatusMeta({ usb_ip: "link-local.example.test" });
    assert.equal(active.badgeCls, "badge b-pass");
    assert.equal(active.waiting, false);
    assert.match(active.tipHtml, /link-local\.example\.test/);

    const xssActive = getUsbStatusMeta({ usb_ip: "<img src=x onerror=alert(1)>" });
    assert.doesNotMatch(xssActive.tipHtml, /<img /);
    assert.match(xssActive.tipHtml, /&lt;img src=x/);

    const plugged = getUsbStatusMeta({ usb_device_connected: true });
    assert.equal(plugged.badgeCls, "badge b-warn");
    assert.equal(plugged.waiting, true);

    const none = getUsbStatusMeta({});
    assert.equal(none.badgeCls, "badge b-muted");
    assert.equal(none.waiting, true);
  });
});
