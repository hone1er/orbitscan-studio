// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  reframeCameraSameAngle,
  computeCadModelAlignment,
  parseDeviationBinary,
  resolveHeatmapGhostOverlay,
  signedDeviationToRgb,
  classifyFaceFromNormal,
  computeFaceCameraPose,
  formatDeviationHover,
  buildHeatmapFixPrompt,
  snapPointOnTriangle,
  artifactUrlToViewportMeshUrl,
  parseViewportMeshBinary,
  formatViewerLivePillState,
  formatLedQuadState,
  MAT_WORLD_TO_VIEW,
  resolveRigVisualDimensions,
  createScanRigLayer,
  computeFrustumOrbitPosition,
  computeViewportViewVectorStl,
  transformViewDirectionBetweenSpaces,
  transformViewSyncStateBetweenSpaces,
  computeCameraPoseFromStlDirection,
  computeCameraPoseFromSyncState,
  isViewAlignmentUsableForScan,
  shouldShowRigCameraIndicator,
  isStaleRigSnapshot,
  resolveRigOverlayPoseOverride,
} from "../../frontend/assets/js/viewport3d.js";

import {
  VIEWCUBE_FACES,
  rotateVecByInvQuat,
  projectViewCubeFaces,
  hitTestViewCubeFace,
  createViewCubeWidget,
} from "../../frontend/assets/js/viewcube.js";

import { clampStageHeightPx, createStageView } from "../../frontend/assets/js/stage_view.js";

import {
  buildCapabilitiesPatch,
  togglePairedDeviceCapability,
  renderPairedDevicesList,
  stitchSummary,
  getUsbStatusMeta,
  AMBIENT_DIM_PROMPT,
  resolveCaptureProfileUiState,
  formatActiveVisionOptics,
  describeActiveVisionState,
  formatPhoneBatteryState,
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

  function buildDeviationBuffers(verticesArr, indicesArr, valuesArr) {
    const vCount = verticesArr.length / 3;
    const fCount = indicesArr.length / 3;
    const geomBuf = new ArrayBuffer(8 + vCount * 12 + fCount * 12);
    const gView = new DataView(geomBuf);
    gView.setUint32(0, vCount, true);
    gView.setUint32(4, fCount, true);
    let off = 8;
    for (let i = 0; i < verticesArr.length; i += 1) {
      gView.setFloat32(off, verticesArr[i], true);
      off += 4;
    }
    for (let i = 0; i < indicesArr.length; i += 1) {
      gView.setUint32(off, indicesArr[i], true);
      off += 4;
    }
    const valuesBuf = new ArrayBuffer(vCount * 4);
    const vView = new DataView(valuesBuf);
    for (let i = 0; i < vCount; i += 1) {
      vView.setFloat32(i * 4, valuesArr[i], true);
    }
    return { geomBuf, valuesBuf };
  }

  it("parseDeviationBinary parses valid little-endian buffers and enforces hash & length guards", () => {
    const verts = [0, 0, 0, 10, 0, 0, 0, 10, 0];
    const idxs = [0, 1, 2];
    const vals = [-1.25, 0.25, 1.5];
    const { geomBuf, valuesBuf } = buildDeviationBuffers(verts, idxs, vals);

    const parsed = parseDeviationBinary(geomBuf, valuesBuf, {
      geomHash: "abc123",
      valuesHash: "abc123",
      expectedHash: "abc123",
    });
    assert.equal(parsed.vertexCount, 3);
    assert.equal(parsed.faceCount, 1);
    assert.equal(parsed.meshHash, "abc123");
    assert.deepEqual(Array.from(parsed.vertices), verts);
    assert.deepEqual(Array.from(parsed.indices), idxs);
    assert.deepEqual(Array.from(parsed.values), vals);

    // Hash mismatch guards
    assert.throws(
      () => parseDeviationBinary(geomBuf, valuesBuf, { geomHash: "hash-a", valuesHash: "hash-b" }),
      /mesh hash mismatch/i
    );
    assert.throws(
      () => parseDeviationBinary(geomBuf, valuesBuf, { geomHash: "hash-a", valuesHash: "hash-a", expectedHash: "hash-c" }),
      /geometry hash mismatch/i
    );
    assert.throws(
      () => parseDeviationBinary(geomBuf, valuesBuf, { geomHash: "", valuesHash: "hash-c", expectedHash: "hash-c" }),
      /geometry hash mismatch/i
    );
    assert.throws(
      () => parseDeviationBinary(geomBuf, valuesBuf, { geomHash: "hash-c", valuesHash: "", expectedHash: "hash-c" }),
      /values hash mismatch/i
    );

    // Truncated / malformed buffer guards
    assert.throws(() => parseDeviationBinary(new ArrayBuffer(4), valuesBuf), /invalid deviation geometry buffer/i);
    assert.throws(() => parseDeviationBinary(geomBuf.slice(0, geomBuf.byteLength - 4), valuesBuf), /byte length mismatch/i);
    assert.throws(() => parseDeviationBinary(geomBuf, valuesBuf.slice(0, valuesBuf.byteLength - 4)), /byte length mismatch/i);
  });

  it("resolveHeatmapGhostOverlay passes rigid preTransform for alignedPair and disables ghost on scale mismatch", () => {
    const mat = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 5, -2, 1, 1];
    const aligned = resolveHeatmapGhostOverlay(
      { alignedPair: true, scanToCadColMajor: mat },
      "/api/sessions/s1/artifacts/scan.stl",
      0.4
    );
    assert.equal(aligned.enabled, true);
    assert.deepEqual(aligned.preTransform, mat);
    assert.equal(aligned.opacity, 0.4);
    assert.equal(aligned.reason, "");

    const mismatched = resolveHeatmapGhostOverlay(
      { alignedPair: false, scanToCadColMajor: mat },
      "/api/sessions/s1/artifacts/scan.stl",
      0.35
    );
    assert.equal(mismatched.enabled, false);
    assert.equal(mismatched.preTransform, null);
    assert.match(mismatched.reason, /scale mismatch/i);

    const noScan = resolveHeatmapGhostOverlay({ alignedPair: true, scanToCadColMajor: mat }, "", 0.35);
    assert.equal(noScan.enabled, false);
    assert.equal(noScan.preTransform, null);
  });

  it("signedDeviationToRgb maps recessed blue, within-band green, and proud red accurately", () => {
    const green = [0x10 / 255, 0xb9 / 255, 0x81 / 255];
    const red = [0xef / 255, 0x44 / 255, 0x44 / 255];
    const blue = [0x3b / 255, 0x82 / 255, 0xf6 / 255];

    const assertRgbClose = (actual, expected) => {
      for (let i = 0; i < 3; i += 1) {
        assert.ok(Math.abs(actual[i] - expected[i]) < 1e-6, `channel ${i}: ${actual[i]} vs ${expected[i]}`);
      }
    };

    assertRgbClose(signedDeviationToRgb(0, 0.5), green);
    assertRgbClose(signedDeviationToRgb(0.5, 0.5), green);
    assertRgbClose(signedDeviationToRgb(-0.5, 0.5), green);
    assertRgbClose(signedDeviationToRgb(Number.NaN, 0.5), green);
    assertRgbClose(signedDeviationToRgb(1.0, 0.5), red);
    assertRgbClose(signedDeviationToRgb(2.5, 0.5), red);
    assertRgbClose(signedDeviationToRgb(-1.0, 0.5), blue);
    assertRgbClose(signedDeviationToRgb(-2.5, 0.5), blue);

    // Midpoint blend between green and red at +1.5T
    const midRed = signedDeviationToRgb(0.75, 0.5);
    assert.ok(midRed[0] > green[0] && midRed[0] < red[0]);
    assert.ok(midRed[1] < green[1] && midRed[1] > red[1]);
  });

  it("classifyFaceFromNormal maps all 6 canonical STL axes", () => {
    assert.deepEqual(classifyFaceFromNormal([0, 0, 1]), { face: "top", label: "Top" });
    assert.deepEqual(classifyFaceFromNormal([0, 0, -1]), { face: "bottom", label: "Bottom" });
    assert.deepEqual(classifyFaceFromNormal([1, 0.2, 0]), { face: "right", label: "Right" });
    assert.deepEqual(classifyFaceFromNormal([-1, 0, 0.1]), { face: "left", label: "Left" });
    assert.deepEqual(classifyFaceFromNormal({ x: 0.1, y: 1, z: 0 }), { face: "back", label: "Back" });
    assert.deepEqual(classifyFaceFromNormal({ x: 0, y: -1, z: -0.2 }), { face: "front", label: "Front" });
  });

  it("formatDeviationHover and buildHeatmapFixPrompt emit accurate signed copy", () => {
    const within = formatDeviationHover(0.12, 0.5, "Top");
    assert.equal(within.signedText, "+0.12 mm");
    assert.equal(within.outOfBand, false);
    assert.equal(within.borderColor, "var(--green)");
    assert.match(within.fullText, /Within ±0\.50 mm/);

    const proud = formatDeviationHover(1.42, 0.5, "Front");
    assert.equal(proud.signedText, "+1.42 mm");
    assert.equal(proud.directionWord, "proud");
    assert.equal(proud.outOfBand, true);
    assert.equal(proud.borderColor, "var(--red)");
    assert.match(proud.fullText, /CAD proud · Front face/);

    const recessed = formatDeviationHover(-0.95, 0.5, "Left");
    assert.equal(recessed.signedText, "-0.95 mm");
    assert.equal(recessed.directionWord, "recessed");
    assert.equal(recessed.outOfBand, true);
    assert.equal(recessed.borderColor, "var(--blue)");
    assert.match(recessed.fullText, /CAD recessed · Left face/);

    assert.equal(
      buildHeatmapFixPrompt({ faceLabel: "Front", signedMm: 1.42, stlPoint: [12.34, -5.67, 8.9] }),
      "Fix Front face (+1.42 mm proud of scan near [12.3, -5.7, 8.9] mm) to match the scan surface."
    );
    assert.equal(
      buildHeatmapFixPrompt({ faceLabel: "Back", signedMm: -0.8, stlPoint: [1, 2, 3] }),
      "Fix Back face (-0.80 mm recessed of scan near [1.0, 2.0, 3.0] mm) to match the scan surface."
    );
  });

  it("snapPointOnTriangle supports vertex snap, edge snap, and Shift free surface", () => {
    const vA = [0, 0, 0];
    const vB = [10, 0, 0];
    const vC = [0, 10, 0];

    const vSnap = snapPointOnTriangle([0.5, 0.4, 0], vA, vB, vC, 2.0, 1.5, false);
    assert.equal(vSnap.mode, "vertex");
    assert.deepEqual(vSnap.point, [0, 0, 0]);

    const eSnap = snapPointOnTriangle([5.0, 0.8, 0], vA, vB, vC, 2.0, 1.5, false);
    assert.equal(eSnap.mode, "edge");
    assert.deepEqual(eSnap.point, [5, 0, 0]);

    const freeShift = snapPointOnTriangle([0.5, 0.4, 0], vA, vB, vC, 2.0, 1.5, true);
    assert.equal(freeShift.mode, "free");
    assert.deepEqual(freeShift.point, [0.5, 0.4, 0]);

    const freeCenter = snapPointOnTriangle([3.5, 3.5, 0], vA, vB, vC, 1.0, 1.0, false);
    assert.equal(freeCenter.mode, "free");
    assert.deepEqual(freeCenter.point, [3.5, 3.5, 0]);
  });

  it("formatViewerLivePillState reports open meshes honestly instead of claiming Watertight", () => {
    const openReady = formatViewerLivePillState({ stage: "ready", elapsed_s: 42, is_watertight: false });
    assert.equal(openReady.phaseText, "Ready · Open Mesh");
    assert.equal(openReady.dotCls, "dot-sm warn");
    assert.equal(openReady.phaseText.includes("Watertight"), false);

    const wtReady = formatViewerLivePillState({ stage: "ready", elapsed_s: 12, is_watertight: true });
    assert.equal(wtReady.phaseText, "Ready · Watertight");
    assert.equal(wtReady.dotCls, "dot-sm ready");

    const unknownReady = formatViewerLivePillState({ stage: "ready", elapsed_s: 12 });
    assert.equal(unknownReady.phaseText, "Ready · Watertight");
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

describe("fast viewport OSMB helpers", () => {
  it("artifactUrlToViewportMeshUrl maps session & job STLs and ignores other URLs", () => {
    assert.equal(
      artifactUrlToViewportMeshUrl("/api/sessions/scan_123/artifacts/calibrated_part_mm.stl"),
      "/api/sessions/scan_123/viewport-mesh/calibrated_part_mm.stl"
    );
    assert.equal(
      artifactUrlToViewportMeshUrl("/api/cad-agent/jobs/cad_456/artifacts/rebuilt_cad_mm.stl?foo=1"),
      "/api/cad-agent/jobs/cad_456/viewport-mesh/rebuilt_cad_mm.stl"
    );
    assert.equal(artifactUrlToViewportMeshUrl("/api/sessions/scan_123/artifacts/mesh_analysis.json"), null);
    assert.equal(artifactUrlToViewportMeshUrl("/api/sessions/scan_123/mesh-edit/preview/e1.stl"), null);
  });

  it("parseViewportMeshBinary parses valid OSMB buffers and rejects bad magic or truncation", () => {
    const buf = new ArrayBuffer(36 + 3 * 12 + 1 * 12);
    const u8 = new Uint8Array(buf);
    u8[0] = 0x4f; u8[1] = 0x53; u8[2] = 0x4d; u8[3] = 0x42; // OSMB
    const dv = new DataView(buf);
    dv.setUint32(4, 3, true); // V
    dv.setUint32(8, 1, true); // F
    [0, 1, 2, 10, 21, 32].forEach((val, idx) => dv.setFloat32(12 + idx * 4, val, true));
    [0, 1, 2, 10, 1, 2, 0, 21, 32].forEach((val, idx) => dv.setFloat32(36 + idx * 4, val, true));
    [0, 1, 2].forEach((val, idx) => dv.setUint32(36 + 36 + idx * 4, val, true));

    const parsed = parseViewportMeshBinary(buf);
    assert.equal(parsed.vertexCount, 3);
    assert.equal(parsed.faceCount, 1);
    assert.deepEqual(parsed.origBounds, [0, 1, 2, 10, 21, 32]);
    assert.deepEqual(Array.from(parsed.indices), [0, 1, 2]);
    assert.equal(parsed.vertices.length, 9);

    const badMagic = buf.slice(0);
    new Uint8Array(badMagic)[0] = 0x58;
    assert.throws(() => parseViewportMeshBinary(badMagic), /magic/i);
    assert.throws(() => parseViewportMeshBinary(buf.slice(0, 40)), /mismatch/i);
    assert.throws(() => parseViewportMeshBinary(buf.slice(0, 12)), /Invalid OSMB/i);
  });
});

describe("Wave 3 Contract W3-F (4-LED quad pill + smooth-part & capture-profile UX)", () => {
  it("formatLedQuadState highlights exact one-hot quadrant bits and hides when idle", () => {
    const off = formatLedQuadState(0, { activeMode: false });
    assert.equal(off.visible, false);
    assert.equal(off.mask, 0);
    assert.equal(off.quadrants.every((q) => !q.active), true);
    assert.equal(off.ariaLabel, "4-Quadrant LEDs: Off");

    const q3 = formatLedQuadState(4, { activeMode: true });
    assert.equal(q3.visible, true);
    assert.equal(q3.mask, 4);
    assert.deepEqual(
      q3.quadrants.map((q) => q.active),
      [false, false, true, false],
    );
    assert.equal(q3.ariaLabel, "4-Quadrant LEDs: Q3 active");

    const pill = formatViewerLivePillState({
      stage: "frustums",
      elapsed_s: 12,
      led_mask: 8,
      photometric_active: true,
    });
    assert.equal(pill.ledQuad.visible, true);
    assert.equal(pill.ledQuad.quadrants[3].active, true);
  });

  it("resolveCaptureProfileUiState gates 4-LED on led_sequence_supported and shows smooth-part guidance before shot #1", () => {
    const unsupported = resolveCaptureProfileUiState({
      rig: { connected: true, led_sequence_supported: false },
      surfaceMode: "smooth_plastic",
      captureProfile: "photometric_4led",
      frameCount: 0,
    });
    assert.equal(unsupported.ledSupported, false);
    assert.equal(unsupported.photometricDisabled, true);
    assert.equal(unsupported.photometricChecked, false);
    assert.equal(unsupported.captureProfile, "standard_rear_1x");
    assert.equal(unsupported.showSmoothGuidance, true);

    const supported = resolveCaptureProfileUiState({
      rig: { connected: true, led_sequence_supported: true, led_quadrants: 4 },
      devices: [{ truedepth_available: true, sensor_mode: "front_truedepth_ir" }],
      surfaceMode: "smooth_plastic",
      captureProfile: "photometric_4led",
      frameCount: 0,
    });
    assert.equal(supported.ledSupported, true);
    assert.equal(supported.truedepthAvailable, true);
    assert.equal(supported.photometricDisabled, false);
    assert.equal(supported.photometricChecked, true);
    assert.equal(supported.captureProfile, "photometric_4led");
    assert.equal(supported.showAmbientPrompt, true);
    assert.equal(supported.ambientPromptText, AMBIENT_DIM_PROMPT);
    assert.equal(AMBIENT_DIM_PROMPT, "Dim ambient room light for best 4-LED shading");

    const afterShot1 = resolveCaptureProfileUiState({
      rig: { connected: true, led_sequence_supported: true },
      surfaceMode: "smooth_plastic",
      captureProfile: "standard_rear_1x",
      frameCount: 1,
    });
    assert.equal(afterShot1.showSmoothGuidance, false);
  });
});

describe("Live AI Rig Control UI helpers", () => {
  it("formatActiveVisionOptics summarizes zoom, torch, LED, focus, and EV cleanly", () => {
    assert.equal(formatActiveVisionOptics(null), "");
    assert.equal(
      formatActiveVisionOptics({
        zoom_factor: 1.5,
        torch: true,
        led_mask: 2,
        focus_position: 0.55,
        ev_bias: 0.3,
      }),
      "1.5× · Torch ON · LED #2 · Focus 0.55 · EV +0.3",
    );
    assert.equal(
      formatActiveVisionOptics({ zoom_factor: 1.0, torch: false, led_mask: 0, focus_position: "auto", ev_bias: 0.0 }),
      "1.0×",
    );
  });

  it("describeActiveVisionState maps idle, armed standby, planning, moving, completed, and aborted states", () => {
    const idle = describeActiveVisionState(null, { session_armed: false, shots_used: 0, max_shots: 12 });
    assert.equal(idle.visible, false);
    assert.equal(idle.navChipVisible, false);

    const standby = describeActiveVisionState(null, { session_armed: true, shots_used: 2, max_shots: 12 });
    assert.equal(standby.visible, false);
    assert.equal(standby.navChipVisible, true);
    assert.equal(standby.navChipText, "AI Armed (2/12)");
    assert.equal(standby.canDisarm, true);

    const planning = describeActiveVisionState(
      { active: true, phase: "planning", purpose: "plan_nbv", message: "AI analyzing mesh…" },
      { session_armed: true, shots_used: 2, max_shots: 12 },
    );
    assert.equal(planning.visible, true);
    assert.equal(planning.isPlanning, true);
    assert.equal(planning.isHardwareMoving, false);
    assert.equal(planning.tone, "plan");
    assert.equal(planning.canStop, false);
    assert.equal(planning.navChipText, "AI Planning NBV");

    const moving = describeActiveVisionState(
      {
        active: true,
        phase: "moving_rig",
        purpose: "mesh_nbv",
        step_index: 2,
        total_steps: 6,
        target_pose: { turntable_deg: 120.5, arm_deg: 32.0 },
        optics: { zoom_factor: 1.5, torch: true },
        shots_used: 3,
        shot_limit: 12,
        message: "Moving rig → Turntable 120.5°, Arm 32.0°",
      },
      { session_armed: true, shots_used: 2, max_shots: 12 },
    );
    assert.equal(moving.visible, true);
    assert.equal(moving.isHardwareMoving, true);
    assert.equal(moving.tone, "live");
    assert.equal(moving.modeLabel, "Mesh NBV Infill");
    assert.equal(moving.poseText, "→ TT 120.5° · Arm 32.0°");
    assert.equal(moving.opticsText, "1.5× · Torch ON");
    assert.equal(moving.progressText, "Shot 2 / 6");
    assert.equal(moving.progressPct, 33);
    assert.equal(moving.budgetText, "Budget 3 / 12");
    assert.equal(moving.canStop, true);
    assert.equal(moving.canDisarm, false);
    assert.equal(moving.navChipTone, "ai-live");
    assert.equal(moving.navChipText, "AI Moving Rig (2/6)");

    const done = describeActiveVisionState(
      { active: false, phase: "completed", purpose: "cad_inspect", message: "Captured shot." },
      { session_armed: true, shots_used: 4, max_shots: 12 },
    );
    assert.equal(done.visible, true);
    assert.equal(done.tone, "ok");
    assert.equal(done.canStop, false);

    const aborted = describeActiveVisionState(
      { active: false, phase: "aborted", purpose: "mesh_nbv", message: "Stopped." },
      { session_armed: true, shots_used: 4, max_shots: 12 },
    );
    assert.equal(aborted.visible, true);
    assert.equal(aborted.tone, "warn");
  });

  it("formatPhoneBatteryState handles missing/invalid values, normal, low, critical, charging, and full", () => {
    assert.equal(formatPhoneBatteryState(null).visible, false);
    assert.equal(formatPhoneBatteryState({ battery_pct: -1 }).visible, false);
    assert.equal(formatPhoneBatteryState({ battery_pct: 101 }).visible, false);
    assert.equal(formatPhoneBatteryState({ battery_pct: "50" }).visible, false);
    assert.equal(formatPhoneBatteryState({ battery_pct: NaN }).visible, false);

    const ok = formatPhoneBatteryState({ battery_pct: 78.4, battery_state: "unplugged" });
    assert.equal(ok.visible, true);
    assert.equal(ok.pct, 78);
    assert.equal(ok.tone, "ok");
    assert.equal(ok.badgeClass, "b-pass");
    assert.equal(ok.shortText, "🔋 78%");
    assert.equal(ok.navText, "🔋 iPhone 78%");

    const warn = formatPhoneBatteryState({ battery_pct: 18, battery_state: "unplugged" });
    assert.equal(warn.tone, "warn");
    assert.equal(warn.badgeClass, "b-a");
    assert.equal(warn.navClass, "status-chip batt-warn");
    assert.equal(warn.shortText, "🪫 18%");

    const bad = formatPhoneBatteryState({ battery_pct: 8, battery_state: "unplugged" });
    assert.equal(bad.tone, "bad");
    assert.equal(bad.badgeClass, "b-fail");
    assert.equal(bad.navClass, "status-chip batt-bad");

    const chg = formatPhoneBatteryState({ battery_pct: 12, battery_state: "charging" });
    assert.equal(chg.charging, true);
    assert.equal(chg.tone, "ok");
    assert.equal(chg.navClass, "status-chip batt-charging");
    assert.equal(chg.shortText, "⚡ 12%");

    const full = formatPhoneBatteryState({ battery_pct: 100, battery_state: "full" });
    assert.equal(full.charging, true);
    assert.equal(full.title.includes("fully charged"), true);
  });

  it("computeFaceCameraPose snaps to all 6 canonical STL faces matching stlToViewMatrix", () => {
    const size = [120, 80, 60];
    const poses = ["top", "bottom", "front", "back", "left", "right"].map((f) => computeFaceCameraPose(f, size));
    const byFace = Object.fromEntries(poses.map((p) => [p.face, p]));
    assert.equal(byFace.top.position[1] > byFace.top.target[1], true);
    assert.equal(byFace.bottom.position[1] < byFace.bottom.target[1], true);
    assert.equal(byFace.front.position[2] > 0, true);
    assert.equal(byFace.back.position[2] < 0, true);
    assert.equal(byFace.left.position[0] < 0, true);
    assert.equal(byFace.right.position[0] > 0, true);
    // Avoid exact pole singularity on top/bottom
    assert.notEqual(byFace.top.position[0], 0);
    assert.notEqual(byFace.bottom.position[0], 0);
    // Distance is scaled to mesh max dimension
    for (const p of poses) {
      const { dist } = unitDir(p.position, p.target);
      assert.ok(dist >= 120 * 1.89 && dist <= 120 * 1.91);
    }
  });

  it("MAT_WORLD_TO_VIEW, resolveRigVisualDimensions, and createScanRigLayer match frustum orbit coordinates", () => {
    // Column-major mapping (x, y, z) -> (x, z, -y) with det = +1
    const apply = (m, [x, y, z]) => [
      m[0] * x + m[4] * y + m[8] * z + m[12],
      m[1] * x + m[5] * y + m[9] * z + m[13],
      m[2] * x + m[6] * y + m[10] * z + m[14],
    ];
    assert.deepEqual(apply(MAT_WORLD_TO_VIEW, [10, 20, 30]), [10, 30, -20]);
    const det =
      MAT_WORLD_TO_VIEW[0] * (MAT_WORLD_TO_VIEW[5] * MAT_WORLD_TO_VIEW[10] - MAT_WORLD_TO_VIEW[6] * MAT_WORLD_TO_VIEW[9])
      - MAT_WORLD_TO_VIEW[4] * (MAT_WORLD_TO_VIEW[1] * MAT_WORLD_TO_VIEW[10] - MAT_WORLD_TO_VIEW[2] * MAT_WORLD_TO_VIEW[9])
      + MAT_WORLD_TO_VIEW[8] * (MAT_WORLD_TO_VIEW[1] * MAT_WORLD_TO_VIEW[6] - MAT_WORLD_TO_VIEW[2] * MAT_WORLD_TO_VIEW[5]);
    assert.equal(det, 1);

    assert.equal(resolveRigVisualDimensions("xl_450").platterRadiusMm, 225);
    assert.equal(resolveRigVisualDimensions("standard", "xl_450").armRadiusMm, 315);
    assert.equal(resolveRigVisualDimensions("macro").platterRadiusMm, 60);
    assert.equal(resolveRigVisualDimensions("standard").armRadiusMm, 220);

    // Lightweight fake Three.js constructors for pure math & lifecycle checks
    const makeVec3 = () => ({ x: 0, y: 0, z: 0, set(a, b, c) { this.x = a; this.y = b; this.z = c; } });
    const makeColor = (hex = 0) => ({ hex, setHex(h) { this.hex = h; } });
    class Obj {
      constructor() { this.children = []; this.position = makeVec3(); this.rotation = makeVec3(); this.visible = true; }
      add(...xs) { this.children.push(...xs); }
      remove(x) { this.children = this.children.filter((c) => c !== x); }
    }
    class Geom { constructor(...size) { this.size = size; this.disposed = false; } rotateX() {} rotateZ() {} setAttribute() {} dispose() { this.disposed = true; } }
    class Mat { constructor(o = {}) { this.color = makeColor(o.color ?? 0); this.opacity = o.opacity ?? 1; this.disposed = false; } dispose() { this.disposed = true; } }
    class Mesh extends Obj { constructor(g, m) { super(); this.geometry = g; this.material = m; } }
    const fakeThree = {
      Group: Obj, Mesh, Line: Mesh, LineSegments: Mesh,
      CylinderGeometry: Geom, RingGeometry: Geom, BoxGeometry: class extends Geom {}, ConeGeometry: Geom, TorusGeometry: Geom, BufferGeometry: Geom,
      BufferAttribute: class { constructor(a, n) { this.array = a; this.itemSize = n; } },
      MeshBasicMaterial: Mat, MeshStandardMaterial: Mat, LineBasicMaterial: Mat,
    };

    const rig = createScanRigLayer(fakeThree);
    assert.equal(rig.isVisible(), false);
    rig.setVisible(true);
    assert.equal(rig.isVisible(), true);
    rig.setPose({ turntable_deg: 60, arm_deg: 35, mat_preset: "xl_450", ai_active: true }, { immediate: true });

    const az = (60 * Math.PI) / 180;
    const el = (35 * Math.PI) / 180;
    assert.ok(Math.abs(rig.armAzimuthGroup.rotation.y - (-az)) < 1e-9);
    assert.ok(Math.abs(rig.armElevGroup.rotation.z - el) < 1e-9);

    // Camera head at local (armRadiusMm, 0, 0) rotated by +el about Z then -az about Y matches frustum orbit
    const r = resolveRigVisualDimensions("xl_450").armRadiusMm;
    const [ex, ey, ez] = computeFrustumOrbitPosition({ turntable_deg: 60, arm_deg: 35, radius_mm: r });
    const lx = r * Math.cos(el);
    const ly = r * Math.sin(el);
    const wx = lx * Math.cos(-az);
    const wz = -lx * Math.sin(-az);
    assert.ok(Math.hypot(wx - ex, ly - ey, wz - ez) < 1e-9);

    // AI accent color switches cleanly to violet (0xa855f7)
    const accentColors = [];
    const walk = (o) => { if (o.material?.color?.hex === 0xa855f7) accentColors.push(o.material.color.hex); for (const c of o.children || []) walk(c); };
    walk(rig.group);
    assert.ok(accentColors.length >= 3);

    // Only the phone moves with the camera: no arm beams, crossbar or posts are drawn over the scan
    const boxes = [];
    const findBoxes = (o) => { if (o.geometry instanceof fakeThree.BoxGeometry) boxes.push(o.geometry.size); for (const c of o.children || []) findBoxes(c); };
    findBoxes(rig.armAzimuthGroup);
    assert.deepEqual(boxes, [[6, 18, 36]]);

    rig.dispose();
    assert.equal(rig.group.children.length, 1);
  });

  it("extracts exact STL view direction and target from Three.js camera pose", () => {
    const overhead = computeViewportViewVectorStl([0, 200, 0], [0, 0, 0]);
    assert.ok(overhead);
    assert.ok(Math.hypot(overhead.view_dir_stl[0], overhead.view_dir_stl[1], overhead.view_dir_stl[2] - 1) < 1e-6);
    assert.ok(Math.abs(overhead.elevation_deg - 90) < 1e-6);

    const front = computeViewportViewVectorStl([200, 0, 0], [0, 0, 0]);
    assert.ok(Math.hypot(front.view_dir_stl[0] - 1, front.view_dir_stl[1], front.view_dir_stl[2]) < 1e-6);
    assert.ok(Math.abs(front.azimuth_deg - 0) < 1e-6);

    const right = computeViewportViewVectorStl([0, 0, -200], [0, 0, 0]);
    assert.ok(Math.hypot(right.view_dir_stl[0], right.view_dir_stl[1] - 1, right.view_dir_stl[2]) < 1e-6);
    assert.ok(Math.abs(right.azimuth_deg - 90) < 1e-6);

    const underside = computeViewportViewVectorStl([0, -150, 0], [0, 0, 0]);
    assert.ok(Math.abs(underside.elevation_deg + 90) < 1e-6);

    // Offset stlToViewMatrix: (x, y, z) -> (x - 10, z - 5, 20 - y)
    const offsetTf = [
      1, 0, 0, 0,
      0, 0, -1, 0,
      0, 1, 0, 0,
      -10, -5, 20, 1,
    ];
    const offPose = computeViewportViewVectorStl([5, 35, -3], [5, 10, -3], offsetTf);
    assert.deepEqual(offPose.target_xyz_mm, [15, 23, 15]);
    assert.ok(Math.abs(offPose.view_dir_stl[2] - 1) < 1e-6);
    assert.equal(computeViewportViewVectorStl([1, 2, 3], [1, 2, 3]), null);
  });

  it("clamps and persists resizable 3D stage height with pointer drag and double-click reset", () => {
    assert.equal(clampStageHeightPx(50, 900), 200);
    assert.equal(clampStageHeightPx(520, 900), 520);
    assert.equal(clampStageHeightPx(2000, 900), Math.round(900 * 0.82));

    const listeners = new Map();
    const mkEl = (id) => {
      const styleMap = new Map();
      const classes = new Set();
      return {
        id,
        style: {
          setProperty: (k, v) => styleMap.set(k, v),
          removeProperty: (k) => styleMap.delete(k),
          getPropertyValue: (k) => styleMap.get(k) || "",
          userSelect: "",
        },
        classList: {
          add: (c) => classes.add(c),
          remove: (c) => classes.delete(c),
          toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
          contains: (c) => classes.has(c),
        },
        addEventListener: (t, fn) => listeners.set(`${id}:${t}`, fn),
        getBoundingClientRect: () => ({ height: 336 }),
        setPointerCapture: () => {},
      };
    };
    const els = {
      studioStageHost: mkEl("studioStageHost"),
      studioStageViewportSlot: mkEl("studioStageViewportSlot"),
      studioStageResizeHandle: mkEl("studioStageResizeHandle"),
      studioPhonePip: mkEl("studioPhonePip"),
    };
    const store = new Map();
    let resizeCalls = 0;
    const sv = createStageView({
      doc: {
        getElementById: (id) => els[id] || null,
        body: { classList: { toggle: () => {} }, style: { userSelect: "" } },
      },
      win: {
        innerHeight: 900,
        requestAnimationFrame: (cb) => cb(),
        localStorage: {
          getItem: (k) => store.get(k) ?? null,
          setItem: (k, v) => store.set(k, v),
          removeItem: (k) => store.delete(k),
        },
      },
      scanViewport: { resize: () => { resizeCalls += 1; } },
      cadViewport: { resize: () => {} },
    });
    sv.bind();
    listeners.get("studioStageResizeHandle:pointerdown")({ clientY: 400, pointerId: 1, preventDefault: () => {} });
    listeners.get("studioStageResizeHandle:pointermove")({ clientY: 564 });
    listeners.get("studioStageResizeHandle:pointerup")({});
    assert.equal(sv.getStageHeight(), 500);
    assert.equal(els.studioStageHost.style.getPropertyValue("--stage-h"), "500px");
    assert.equal(store.get("orbitscan_stage_height_px"), "500");
    assert.ok(resizeCalls >= 2);

    listeners.get("studioStageResizeHandle:dblclick")({});
    assert.equal(sv.getStageHeight(), null);
    assert.equal(els.studioStageHost.style.getPropertyValue("--stage-h"), "");
    assert.equal(store.has("orbitscan_stage_height_px"), false);
  });
});

describe("Raw Scan <-> Rebuilt CAD cross-viewport angle sync", () => {
  it("transforms viewing directions accurately between scan and CAD STL spaces and round-trips", () => {
    // 40° yaw rotation around +Z (column-major)
    const ang = (40 * Math.PI) / 180;
    const c = Math.cos(ang);
    const s = Math.sin(ang);
    const scanToCad = [
      c, s, 0, 0,
      -s, c, 0, 0,
      0, 0, 1, 0,
      12, -8, 4, 1,
    ];
    const scanDir = [0.6, 0.7, 0.387298];
    const cadDir = transformViewDirectionBetweenSpaces(scanDir, scanToCad, "scan_to_cad");
    assert.ok(cadDir);
    assert.ok(Math.abs(Math.hypot(...cadDir) - 1) < 1e-6);

    // Round-trip back to scan space must recover the exact original normalized direction
    const roundTrip = transformViewDirectionBetweenSpaces(cadDir, scanToCad, "cad_to_scan");
    const scanLen = Math.hypot(...scanDir);
    for (let i = 0; i < 3; i += 1) {
      assert.ok(Math.abs(roundTrip[i] - scanDir[i] / scanLen) < 1e-5);
    }

    // Mapping CAD direction into Three.js view pose and reading it back recovers the exact CAD STL direction
    const pose = computeCameraPoseFromStlDirection(cadDir, MAT_WORLD_TO_VIEW, [329.5, 157.0, 110.9], 1.8);
    assert.ok(pose);
    const readBack = computeViewportViewVectorStl(pose.position, pose.target, MAT_WORLD_TO_VIEW);
    for (let i = 0; i < 3; i += 1) {
      assert.ok(Math.abs(readBack.view_dir_stl[i] - cadDir[i]) < 1e-5);
    }
  });

  it("rejects scan_canonical.stl dev.view_alignment and prefers cachedVa when alignment_version ties (v2 vs v2)", () => {
    const parseRigid4x4 = (m) => (Array.isArray(m) && m.length === 4 ? m : null);
    const invertRigid4x4 = (m) => m;
    const rowMajorToColMajor = (m) => {
      const out = [];
      for (let c = 0; c < 4; c += 1) for (let r = 0; r < 4; r += 1) out.push(m[r][c]);
      return out;
    };
    const eye = [
      [1, 0, 0, 0],
      [0, 1, 0, 0],
      [0, 0, 1, 0],
      [0, 0, 0, 1],
    ];
    const ang = (-16.31 * Math.PI) / 180;
    const c = Math.cos(ang);
    const s = Math.sin(ang);
    const trueRigid = [
      [c, -s, 0, 7.56],
      [s, c, 0, -6.43],
      [0, 0, 1, 0.36],
      [0, 0, 0, 1],
    ];

    assert.equal(isViewAlignmentUsableForScan({ scan_file: "scan_canonical.stl" }, "calibrated_part_mm.stl"), false);
    assert.equal(isViewAlignmentUsableForScan({ scan_file: "calibrated_part_mm.stl" }, "calibrated_part_mm.stl"), true);

    // Without cachedVa: scan_canonical.stl devVa AND its cad_to_scan_transform must be rejected and trigger fetch
    const devCanonical = {
      grade: "PASS",
      scan_path: "/tmp/work/scan_canonical.stl",
      cad_to_scan_transform: eye,
      view_alignment: {
        alignment_version: 2,
        same_scale: true,
        scan_file: "scan_canonical.stl",
        scan_to_cad_rotation: eye,
        scan_to_cad_rigid: eye,
      },
    };
    const beforeFetch = computeCadModelAlignment(
      devCanonical,
      null,
      { parseRigid4x4, invertRigid4x4, rowMajorToColMajor },
      { scanFileName: "calibrated_part_mm.stl" }
    );
    assert.equal(beforeFetch.scanToCadColMajor, null);
    assert.equal(beforeFetch.needsViewAlignmentFetch, true);

    // Once cachedVa (v2) arrives for calibrated_part_mm.stl, it MUST beat devVa (also v2!)
    const cachedTrue = {
      alignment_version: 2,
      same_scale: true,
      scan_file: "calibrated_part_mm.stl",
      scan_to_cad_rotation: trueRigid,
      scan_to_cad_rigid: trueRigid,
    };
    const afterFetch = computeCadModelAlignment(
      devCanonical,
      cachedTrue,
      { parseRigid4x4, invertRigid4x4, rowMajorToColMajor },
      { scanFileName: "calibrated_part_mm.stl" }
    );
    assert.deepEqual(afterFetch.scanToCadColMajor, rowMajorToColMajor(trueRigid));
    assert.equal(afterFetch.alignedPair, true);
    assert.equal(afterFetch.needsViewAlignmentFetch, false);
  });

  it("preserves exact camera-space projection across Top, Bottom, Front, Side, and panned oblique views for rigid pairs", () => {
    // Realistic -16.3° yaw + translation rigid scan->CAD transform (Test part geometry)
    const ang = (-16.31 * Math.PI) / 180;
    const c = Math.cos(ang);
    const s = Math.sin(ang);
    // Column-major 4x4: p_cad = R * p_scan + t
    const scanToCad = [
      c, s, 0, 0,
      -s, c, 0, 0,
      0, 0, 1, 0,
      7.56, -6.43, 0.36, 1,
    ];
    const stlToViewScan = [
      1, 0, 0, 0,
      0, 0, -1, 0,
      0, 1, 0, 0,
      15.36, 0, -1.01, 1,
    ];
    const stlToViewCad = [
      1, 0, 0, 0,
      0, 0, -1, 0,
      0, 1, 0, 0,
      -0.55, 0, 0.45, 1,
    ];
    const applyM = (m, p) => [
      m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12],
      m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13],
      m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14],
    ];
    const invM = (m, p) => {
      const dx = p[0] - m[12];
      const dy = p[1] - m[13];
      const dz = p[2] - m[14];
      return [
        m[0] * dx + m[1] * dy + m[2] * dz,
        m[4] * dx + m[5] * dy + m[6] * dz,
        m[8] * dx + m[9] * dy + m[10] * dz,
      ];
    };
    const cross = (a, b) => [
      a[1] * b[2] - a[2] * b[1],
      a[2] * b[0] - a[0] * b[2],
      a[0] * b[1] - a[1] * b[0],
    ];
    const norm = (v) => {
      const l = Math.hypot(v[0], v[1], v[2]) || 1;
      return [v[0] / l, v[1] / l, v[2] / l];
    };
    const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    const lookBasis = (pos, tgt) => {
      const z = norm([pos[0] - tgt[0], pos[1] - tgt[1], pos[2] - tgt[2]]);
      const x = norm(cross([0, 1, 0], z));
      const y = cross(z, x);
      return { x, y, z };
    };
    const projectInCam = (ptView, pos, tgt) => {
      const { x, y, z } = lookBasis(pos, tgt);
      const d = [ptView[0] - pos[0], ptView[1] - pos[1], ptView[2] - pos[2]];
      return [dot(d, x), dot(d, y), dot(d, z)];
    };

    // Sample asymmetric 3D feature point on scan and its aligned twin on CAD
    const pScanStl = [82.0, -41.5, 63.0];
    const pCadStl = applyM(scanToCad, pScanStl);
    const pScanView = applyM(stlToViewScan, pScanStl);
    const pCadView = applyM(stlToViewCad, pCadStl);

    const testViews = [
      { name: "Top (pole)", pos: [0, 645, 1.2], tgt: [0, 45, 0] },
      { name: "Bottom (pole)", pos: [0, -555, 1.2], tgt: [0, 45, 0] },
      { name: "Front", pos: [0, 45, 580], tgt: [0, 45, 0] },
      { name: "Right", pos: [580, 45, 0], tgt: [0, 45, 0] },
      { name: "Oblique panned", pos: [290, 260, 410], tgt: [22, 58, -14] },
    ];

    for (const tv of testViews) {
      const { y: upView } = lookBasis(tv.pos, tv.tgt);
      const dirView = norm([tv.pos[0] - tv.tgt[0], tv.pos[1] - tv.tgt[1], tv.pos[2] - tv.tgt[2]]);
      const mapDirStl = (m, v) => norm([
        m[0] * v[0] + m[1] * v[1] + m[2] * v[2],
        m[4] * v[0] + m[5] * v[1] + m[6] * v[2],
        m[8] * v[0] + m[9] * v[1] + m[10] * v[2],
      ]);
      const cadState = {
        dirStl: mapDirStl(stlToViewCad, dirView),
        upStl: mapDirStl(stlToViewCad, upView),
        camPosStl: invM(stlToViewCad, tv.pos),
        targetStl: invM(stlToViewCad, tv.tgt),
        relDist: 2.0,
      };
      const syncedScan = transformViewSyncStateBetweenSpaces(cadState, scanToCad, {
        direction: "cad_to_scan",
        alignedPair: true,
      });
      const scanPose = computeCameraPoseFromSyncState(syncedScan, stlToViewScan, [311.5, 190.9, 90.7]);
      const projCad = projectInCam(pCadView, tv.pos, tv.tgt);
      const projScan = projectInCam(pScanView, scanPose.position, scanPose.target);
      for (let k = 0; k < 3; k += 1) {
        assert.ok(
          Math.abs(projCad[k] - projScan[k]) < 0.05,
          `${tv.name} axis ${k} mismatch: cad=${projCad[k]} scan=${projScan[k]}`
        );
      }
    }
  });
});

describe("Rig camera/arc auto-hide after scan complete & platter-only mode", () => {
  it("hides phone and elevation arc when scan_complete is true, and restores them when AI moves the rig", () => {
    assert.equal(shouldShowRigCameraIndicator({ scan_complete: false }), true);
    assert.equal(shouldShowRigCameraIndicator({ scan_complete: true }), false);
    assert.equal(shouldShowRigCameraIndicator({ scan_complete: true, ai_active: true }), true);
    assert.equal(shouldShowRigCameraIndicator({ scan_complete: true, busy: true }), true);
    assert.equal(shouldShowRigCameraIndicator({ scan_complete: true, scanning: true }), true);
    assert.equal(shouldShowRigCameraIndicator({ scan_complete: false, ai_active: true, platter_only: true }), false);

    class MockObj {
      constructor() {
        this.children = [];
        this.position = { set: () => {} };
        this.rotation = { x: 0, y: 0, z: 0 };
        this.visible = true;
      }
      add(...items) { this.children.push(...items); }
      remove(item) { this.children = this.children.filter((c) => c !== item); }
    }
    const mockThree = {
      Group: MockObj,
      Mesh: class extends MockObj { constructor(g, m) { super(); this.geometry = g; this.material = m; } },
      Line: class extends MockObj { constructor(g, m) { super(); this.geometry = g; this.material = m; } },
      LineSegments: class extends MockObj { constructor(g, m) { super(); this.geometry = g; this.material = m; } },
      CylinderGeometry: class { dispose() {} },
      RingGeometry: class { dispose() {} },
      BoxGeometry: class { dispose() {} },
      TorusGeometry: class { dispose() {} },
      ConeGeometry: class { rotateZ() {} dispose() {} },
      BufferGeometry: class { setAttribute() {} dispose() {} },
      BufferAttribute: class {},
      MeshStandardMaterial: class { constructor() { this.color = { setHex() {} }; } dispose() {} },
      MeshBasicMaterial: class { constructor() { this.color = { setHex() {} }; } dispose() {} },
      LineBasicMaterial: class { constructor() { this.color = { setHex() {} }; } dispose() {} },
    };

    const layer = createScanRigLayer(mockThree);
    layer.setVisible(true);
    layer.setPose({ turntable_deg: 30, arm_deg: 25, scan_complete: false }, { immediate: true });
    assert.equal(layer.isCameraIndicatorVisible(), true);
    assert.equal(layer.armAzimuthGroup.children[1].visible, true); // trackGroup
    assert.equal(layer.armElevGroup.children[0].visible, true); // cameraHeadGroup

    // Scan complete: platter stays visible, phone + angle arc hide
    layer.setPose({ turntable_deg: 30, arm_deg: 25, scan_complete: true, ai_active: false, busy: false }, { immediate: true });
    assert.equal(layer.isVisible(), true);
    assert.equal(layer.isCameraIndicatorVisible(), false);
    assert.equal(layer.armAzimuthGroup.children[1].visible, false);
    assert.equal(layer.armElevGroup.children[0].visible, false);

    // AI starts moving rig: phone + angle arc reappear
    layer.setPose({ turntable_deg: 60, arm_deg: 40, scan_complete: true, ai_active: true }, { immediate: true });
    assert.equal(layer.isCameraIndicatorVisible(), true);
    assert.equal(layer.armAzimuthGroup.children[1].visible, true);
    assert.equal(layer.armElevGroup.children[0].visible, true);

    // Platter-only layer for CAD / Heatmap tabs keeps platter visible and phone + arc always hidden
    const cadPlatter = createScanRigLayer(mockThree, { platterOnly: true });
    cadPlatter.setVisible(true);
    cadPlatter.setPose({ mat_preset: "xl_450", ai_active: true, platter_only: true }, { immediate: true });
    assert.equal(cadPlatter.isVisible(), true);
    assert.equal(cadPlatter.isCameraIndicatorVisible(), false);
    assert.equal(cadPlatter.getState().dimKey, "xl_450");

    // Streaming live busy poses interpolates linearly over short 75 ms intervals and handles unwrapped angles
    let fakeNow = 0;
    let queuedRaf = null;
    const liveLayer = createScanRigLayer(mockThree, {
      rafFn: (cb) => { queuedRaf = cb; return 1; },
      cancelRafFn: () => { queuedRaf = null; },
      nowFn: () => fakeNow,
    });
    liveLayer.setVisible(true);
    liveLayer.setPose({ turntable_deg: 0, arm_deg: 20, busy: true }, { immediate: true });
    liveLayer.setPose({ turntable_deg: 15, arm_deg: 30, busy: true });
    assert.equal(typeof queuedRaf, "function");
    fakeNow = 37.5; // half of 75 ms linear live tracking tween
    queuedRaf(fakeNow);
    const mid = liveLayer.getState();
    assert.ok(Math.abs(mid.curAzDeg - 7.5) < 0.2, `expected linear midpoint ~7.5°, got ${mid.curAzDeg}`);
    assert.ok(Math.abs(mid.curElDeg - 25.0) < 0.2, `expected linear midpoint ~25°, got ${mid.curElDeg}`);

    // Unwrapped large negative turntable delta wraps cleanly to shortest +-180° path
    liveLayer.setPose({ turntable_deg: 720, arm_deg: 20, busy: false }, { immediate: true });
    liveLayer.setPose({ turntable_deg: 10, arm_deg: 20, busy: true });
    fakeNow = 1000;
    queuedRaf(fakeNow);
    assert.ok(Math.abs((liveLayer.getState().curAzDeg % 360) - 10) < 0.2);
  });
});

describe("Interactive 3D ViewCube gizmo", () => {
  it("projects front-facing cube faces and hit-tests clicked faces accurately", () => {
    assert.equal(VIEWCUBE_FACES.length, 6);
    const v = rotateVecByInvQuat([0, 0, 1], [0, 0, 0, 1]);
    assert.deepEqual(v, [0, 0, 1]);

    const projected = projectViewCubeFaces([0, 0, 0, 1], { centerX: 50, centerY: 50, scale: 24 });
    assert.equal(projected.length, 1);
    assert.equal(projected[0].key, "front");
    assert.equal(hitTestViewCubeFace(50, 50, projected), "front");
    assert.equal(hitTestViewCubeFace(2, 2, projected), null);
  });

  it("wires SVG face clicks and home button clicks on createViewCubeWidget", () => {
    const faceClickHandlers = new Map();
    let homeClick = null;
    const mkNode = (tag) => {
      const node = {
        tag,
        style: {},
        attrs: {},
        children: [],
        get firstChild() { return this.children[0] || null; },
        setAttribute(k, v) { this.attrs[k] = v; },
        append(...items) { this.children.push(...items); },
        appendChild(item) { this.children.push(item); return item; },
        removeChild(item) { this.children = this.children.filter((c) => c !== item); return item; },
        addEventListener(type, fn) {
          if (type === "click" && this.attrs["data-face"]) faceClickHandlers.set(this.attrs["data-face"], fn);
          if (type === "click" && tag === "button") homeClick = fn;
        },
        removeEventListener() {},
        remove() {},
      };
      return node;
    };
    const container = mkNode("div");
    const doc = {
      createElement: (tag) => mkNode(tag),
      createElementNS: (_ns, tag) => mkNode(tag),
    };
    let selectedFace = null;
    let resetCount = 0;
    const widget = createViewCubeWidget({
      container,
      doc,
      onSelectFace: (f) => { selectedFace = f; },
      onResetView: () => { resetCount += 1; },
      testIdPrefix: "viewer3d-viewcube",
    });
    widget.update([0, 0, 0, 1]);
    assert.equal(widget.element.attrs["data-testid"], "viewer3d-viewcube-widget");
    assert.equal(widget.svg.attrs["data-testid"], "viewer3d-viewcube-svg");
    assert.equal(widget.homeBtn.attrs["data-testid"], "viewer3d-viewcube-home-btn");

    faceClickHandlers.get("top")({ stopPropagation() {} });
    assert.equal(selectedFace, "top");
    homeClick({ stopPropagation() {} });
    assert.equal(resetCount, 1);
  });
});

describe("Rig animation monotonic snapshot & pipelined-photo guards", () => {
  it("prevents pipelined frame_added poses from pulling a connected rig arm backward", () => {
    assert.equal(
      resolveRigOverlayPoseOverride({ connected: true, turntable_deg: 180, arm_deg: 51 }, { turntable_deg: 150, arm_deg: 51 }),
      null
    );
    assert.deepEqual(
      resolveRigOverlayPoseOverride({ connected: false }, { turntable_deg: 150, arm_deg: 51 }),
      { turntable_deg: 150, arm_deg: 51 }
    );
    assert.deepEqual(
      resolveRigOverlayPoseOverride(null, { turntable_deg: 40, arm_deg: 30 }),
      { turntable_deg: 40, arm_deg: 30 }
    );
    assert.equal(resolveRigOverlayPoseOverride({ connected: false }, null), null);
    assert.equal(resolveRigOverlayPoseOverride({ connected: false }, {}), null);
  });

  it("rejects out-of-order status_seq within the same status_epoch and allows resets or missing seq", () => {
    const cur = { status_epoch: "ep1", status_seq: 12, turntable_deg: 180 };
    assert.equal(isStaleRigSnapshot({ status_epoch: "ep1", status_seq: 11, turntable_deg: 170 }, cur), true);
    assert.equal(isStaleRigSnapshot({ status_epoch: "ep1", status_seq: 12, turntable_deg: 180 }, cur), false);
    assert.equal(isStaleRigSnapshot({ status_epoch: "ep1", status_seq: 13, turntable_deg: 190 }, cur), false);
    assert.equal(isStaleRigSnapshot(cur, cur), false);
    assert.equal(isStaleRigSnapshot({ status_epoch: "ep2", status_seq: 1, turntable_deg: 0 }, cur), false);
    assert.equal(isStaleRigSnapshot({ turntable_deg: 0 }, cur), false);
    assert.equal(isStaleRigSnapshot({ status_epoch: "ep1", status_seq: 1 }, { turntable_deg: 0 }), false);
  });
});
