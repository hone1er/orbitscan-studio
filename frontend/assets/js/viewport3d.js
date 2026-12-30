// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Three.js 3D STL viewport, shadow-free 360° camera-mounted lighting, stlToView framing,
 * Sim(3) taillight CAD-vs-raw-scan angle sync, 2-point caliper Measure & Snap Scale,
 * and binary Float32 3D signed deviation heatmap overlay with section clipping.
 */

import { cacheBustUrl, showToast } from "./dom.js";
import { applyCreaseNormals } from "./crease_normals.js";
import { createViewCubeWidget } from "./viewcube.js";

const CREASE_NORMALS_MAX_FACES = 120_000;

function computeViewportNormals(geom, threeMod) {
  const faceCount = geom?.index
    ? Math.floor(geom.index.count / 3)
    : Math.floor((geom?.getAttribute?.("position")?.count || 0) / 3);
  if (faceCount > 0 && faceCount <= CREASE_NORMALS_MAX_FACES) {
    applyCreaseNormals(geom, threeMod);
  } else {
    geom.computeVertexNormals();
  }
}

let THREE = null;
let OrbitControls = null;
let STLLoader = null;

/** Load offline vendored three.js modules in parallel via the page's <script type="importmap">. */
export async function loadThreeModules() {
  if (THREE && OrbitControls && STLLoader) {
    return { THREE, OrbitControls, STLLoader };
  }
  const [threeMod, controlsMod, loaderMod] = await Promise.all([
    import("three"),
    import("three/addons/controls/OrbitControls.js"),
    import("three/addons/loaders/STLLoader.js"),
  ]);
  THREE = threeMod;
  OrbitControls = controlsMod.OrbitControls;
  STLLoader = loaderMod.STLLoader;
  return { THREE, OrbitControls, STLLoader };
}

const MAX_VIEWPORT_MESH_CACHE = 8;
const _IS_LITTLE_ENDIAN = new Uint8Array(new Uint32Array([1]).buffer)[0] === 1;
const viewportMeshCache = new Map();

export const LIVE_MESH_MAX_FACES = 80_000;
export const LIVE_MESH_MAX_VERTS = 160_000;
export const CAMERA_FRUSTUM_MAX_COUNT = 256;

export const LIVE_STAGE_LABELS = Object.freeze({
  frustums: "Tracking Poses",
  hull: "Building Live · Coarse Hull",
  preview: "Refining Preview Mesh",
  final: "Finalizing Solid",
  ready: "Ready · Watertight",
});

/**
 * Format 4-quadrant LED indicator state inside `#viewerLivePill`.
 * Bits: 1=Q1, 2=Q2, 4=Q3, 8=Q4 (one-hot during photometric_4led stereo).
 */
export function formatLedQuadState(ledMask = 0, { activeMode = false } = {}) {
  const raw = Number(ledMask);
  const mask = Number.isFinite(raw) && raw >= 0 ? (Math.trunc(raw) & 0x0f) : 0;
  const quadrants = [1, 2, 4, 8].map((bit, idx) => ({
    bit,
    index: idx + 1,
    label: `Q${idx + 1}`,
    active: Boolean(mask & bit),
  }));
  const activeLabels = quadrants.filter((q) => q.active).map((q) => q.label);
  return {
    mask,
    quadrants,
    visible: Boolean(activeMode || mask > 0),
    ariaLabel: activeLabels.length
      ? `4-Quadrant LEDs: ${activeLabels.join(", ")} active`
      : "4-Quadrant LEDs: Off",
  };
}

/**
 * Format honest #viewerLivePill copy & badge state.
 * Strictly never fabricates ETA or unmeasured ±mm accuracy claims.
 */
export function formatViewerLivePillState({
  stage = "frustums",
  elapsed_s = 0,
  eta_s = null,
  coverage_pct = null,
  frames_integrated = null,
  scale_source = "",
  rms_mm = null,
  is_watertight = null,
  led_mask = 0,
  photometric_active = false,
} = {}) {
  const stageKey = String(stage || "frustums").toLowerCase();
  const isOpenReady = stageKey === "ready" && is_watertight === false;
  const phaseText = isOpenReady
    ? "Ready · Open Mesh"
    : (LIVE_STAGE_LABELS[stageKey] || "Building Live…");
  const elapsedVal = Number(elapsed_s);
  const elapsedSec = Number.isFinite(elapsedVal) && elapsedVal >= 0 ? Math.round(elapsedVal) : 0;
  const etaVal = eta_s === null || eta_s === undefined || eta_s === "" ? NaN : Number(eta_s);
  const hasEta = Number.isFinite(etaVal) && etaVal > 0;
  const timeText = hasEta ? `${elapsedSec}s · ~${Math.round(etaVal)}s left` : `${elapsedSec}s`;

  const covVal = coverage_pct === null || coverage_pct === undefined || coverage_pct === "" ? NaN : Number(coverage_pct);
  const framesVal = frames_integrated === null || frames_integrated === undefined || frames_integrated === "" ? NaN : Number(frames_integrated);
  let coverageText = "0% coverage";
  if (Number.isFinite(covVal) && covVal >= 0) {
    const pct = Math.max(0, Math.min(100, Math.round(covVal)));
    coverageText = Number.isFinite(framesVal) && framesVal > 0 ? `${pct}% coverage · ${Math.round(framesVal)} shots` : `${pct}% coverage`;
  } else if (Number.isFinite(framesVal) && framesVal > 0) {
    coverageText = `${Math.round(framesVal)} shots`;
  }

  const src = String(scale_source || "").trim().toLowerCase();
  const rmsVal = rms_mm === null || rms_mm === undefined || rms_mm === "" ? NaN : Number(rms_mm);
  const hasRms = Number.isFinite(rmsVal) && rmsVal >= 0;
  let scaleBadgeCls = "b-warn";
  let scaleBadgeText = "Scale Pending";
  if (src === "rig_calibrated" && hasRms) {
    scaleBadgeCls = "b-pass";
    scaleBadgeText = `Rig Cal (±${rmsVal.toFixed(2)} mm)`;
  } else if (src === "aruco" && hasRms) {
    scaleBadgeCls = "b-pass";
    scaleBadgeText = `ArUco (±${rmsVal.toFixed(2)} mm)`;
  } else if (src === "caliper") {
    scaleBadgeCls = "b-pass";
    scaleBadgeText = "2-Pt Caliper";
  } else if (src === "unverified") {
    scaleBadgeCls = "b-warn";
    scaleBadgeText = "Scale Not Verified";
  }

  const dotCls = isOpenReady
    ? "dot-sm warn"
    : (stageKey === "ready" ? "dot-sm ready" : "dot-sm live");
  const ledQuad = formatLedQuadState(led_mask, { activeMode: Boolean(photometric_active) });
  return {
    stageKey,
    phaseText,
    timeText,
    coverageText,
    scaleBadgeCls,
    scaleBadgeText,
    dotCls,
    ledQuad,
  };
}

/**
 * Format compact server CPU load & free unified RAM pill (`#hostResourcePill`).
 * Strictly omits hostnames, LAN IPs, and PII; highlights amber when free RAM < 3.0 GB.
 */
export function formatHostResourcePill(hostResources) {
  if (!hostResources || typeof hostResources !== "object") {
    return {
      visible: false,
      text: "",
      lowRam: false,
      cls: "status-chip host-resource-pill",
    };
  }
  const load1 = Number(hostResources.load_avg_1m);
  const availMb = Number(hostResources.ram_available_mb);
  const totalMb = Number(hostResources.ram_total_mb);
  const parts = [];
  if (Number.isFinite(load1) && load1 >= 0) {
    parts.push(`CPU ${load1.toFixed(1)}`);
  }
  let lowRam = false;
  if (Number.isFinite(availMb) && availMb > 0) {
    const freeGb = availMb / 1024;
    parts.push(`RAM ${freeGb.toFixed(1)} GB free`);
    if (Number.isFinite(totalMb) && totalMb > 0 && freeGb < 3.0) {
      lowRam = true;
    } else if (freeGb < 3.0) {
      lowRam = true;
    }
  }
  if (!parts.length) {
    return {
      visible: false,
      text: "",
      lowRam: false,
      cls: "status-chip host-resource-pill",
    };
  }
  return {
    visible: true,
    text: parts.join(" · "),
    lowRam,
    cls: lowRam ? "status-chip host-resource-pill warn" : "status-chip host-resource-pill",
  };
}

/**
 * Compute camera frustum position on the orbital sphere in Three.js Y-up view coordinates.
 */
export function computeFrustumOrbitPosition({ turntable_deg = 0, arm_deg = 25, radius_mm = 220 } = {}) {
  const az = ((Number(turntable_deg) || 0) * Math.PI) / 180;
  const el = ((Number(arm_deg) || 25) * Math.PI) / 180;
  const r = Math.max(20, Number(radius_mm) || 220);
  const horiz = r * Math.cos(el);
  return [horiz * Math.cos(az), r * Math.sin(el), horiz * Math.sin(az)];
}

/**
 * Pure requestAnimationFrame cross-fade tween helper that cancels cleanly when `isCancelled()` returns true.
 */
export function startCrossFadeTween({
  durationMs = 220,
  isCancelled = () => false,
  onProgress = () => {},
  onComplete = () => {},
  onCancel = () => {},
  rafFn = (cb) => (typeof requestAnimationFrame === "function" ? requestAnimationFrame(cb) : setTimeout(() => cb(Date.now()), 16)),
  cancelRafFn = (id) => (typeof cancelAnimationFrame === "function" ? cancelAnimationFrame(id) : clearTimeout(id)),
  nowFn = () => (typeof performance !== "undefined" && performance.now ? performance.now() : Date.now()),
} = {}) {
  const dur = Math.max(0, Number(durationMs) || 0);
  let rafId = null;
  let stopped = false;

  const stop = () => {
    if (stopped) return;
    stopped = true;
    if (rafId !== null) {
      cancelRafFn(rafId);
      rafId = null;
    }
    onCancel();
  };

  if (dur <= 0) {
    if (isCancelled()) {
      stop();
      return { cancel: stop };
    }
    onProgress(1);
    stopped = true;
    onComplete();
    return { cancel: stop };
  }

  const startMs = nowFn();
  const step = (now) => {
    rafId = null;
    if (stopped || isCancelled()) {
      stop();
      return;
    }
    const ts = Number.isFinite(now) ? now : nowFn();
    const t = Math.max(0, Math.min(1, (ts - startMs) / dur));
    onProgress(t);
    if (t >= 1) {
      stopped = true;
      onComplete();
      return;
    }
    rafId = rafFn(step);
  };
  rafId = rafFn(step);
  return { cancel: stop };
}

/**
 * Fixed column-major 4×4 mapping from ArUco calibration mat world mm `(x, y, z)`
 * into Three.js Y-up view coordinates `(x, z, -y)` (`det = +1`, origin locked at platter center).
 */
export const MAT_WORLD_TO_VIEW = Object.freeze([
  1, 0, 0, 0,
  0, 0, -1, 0,
  0, 1, 0, 0,
  0, 0, 0, 1,
]);

/**
 * Extract camera view direction & orbit target in STL/scan Z-up millimeters
 * from a Three.js Y-up viewport camera & controls target.
 */
export function computeViewportViewVectorStl(cameraPos, targetPos, stlToView = MAT_WORLD_TO_VIEW) {
  const toVec3 = (v) => {
    if (Array.isArray(v) && v.length >= 3) {
      return [Number(v[0]), Number(v[1]), Number(v[2])];
    }
    if (v && typeof v === "object") {
      return [Number(v.x), Number(v.y), Number(v.z)];
    }
    return null;
  };
  const cam = toVec3(cameraPos);
  const tgt = toVec3(targetPos);
  if (!cam || !tgt) return null;
  if (!cam.every(Number.isFinite) || !tgt.every(Number.isFinite)) return null;

  const dx = cam[0] - tgt[0];
  const dy = cam[1] - tgt[1];
  const dz = cam[2] - tgt[2];
  const dist = Math.hypot(dx, dy, dz);
  if (!Number.isFinite(dist) || dist < 1e-6) return null;
  const d = [dx / dist, dy / dist, dz / dist];

  const m = (Array.isArray(stlToView) && stlToView.length === 16) || (stlToView && stlToView.length === 16)
    ? stlToView
    : MAT_WORLD_TO_VIEW;

  const vx = m[0] * d[0] + m[1] * d[1] + m[2] * d[2];
  const vy = m[4] * d[0] + m[5] * d[1] + m[6] * d[2];
  const vz = m[8] * d[0] + m[9] * d[1] + m[10] * d[2];
  const vLen = Math.hypot(vx, vy, vz);
  if (!Number.isFinite(vLen) || vLen < 1e-6) return null;
  const view_dir_stl = [vx / vLen, vy / vLen, vz / vLen];

  const dt = [tgt[0] - m[12], tgt[1] - m[13], tgt[2] - m[14]];
  const round4 = (n) => Number(n.toFixed(4));
  const target_xyz_mm = [
    round4(m[0] * dt[0] + m[1] * dt[1] + m[2] * dt[2]),
    round4(m[4] * dt[0] + m[5] * dt[1] + m[6] * dt[2]),
    round4(m[8] * dt[0] + m[9] * dt[1] + m[10] * dt[2]),
  ];

  const elevation_deg = (Math.asin(Math.max(-1, Math.min(1, view_dir_stl[2]))) * 180) / Math.PI;
  const azimuth_deg = (((Math.atan2(view_dir_stl[1], view_dir_stl[0]) * 180) / Math.PI) + 360) % 360;
  return { view_dir_stl, target_xyz_mm, elevation_deg, azimuth_deg };
}

/**
 * Transform a unit viewing direction in STL space (+Z up) between Raw Scan and Rebuilt CAD spaces
 * using the column-major 4x4 `scanToCadColMajor` rigid/rotation matrix (or identity if unavailable).
 */
export function transformViewDirectionBetweenSpaces(dirStl, scanToCadColMajor = null, direction = "scan_to_cad") {
  if (!Array.isArray(dirStl) || dirStl.length < 3) return null;
  const dx = Number(dirStl[0]);
  const dy = Number(dirStl[1]);
  const dz = Number(dirStl[2]);
  if (!Number.isFinite(dx) || !Number.isFinite(dy) || !Number.isFinite(dz)) return null;
  const dLen = Math.hypot(dx, dy, dz);
  if (dLen < 1e-6) return null;
  const ux = dx / dLen;
  const uy = dy / dLen;
  const uz = dz / dLen;

  const hasTf = (Array.isArray(scanToCadColMajor) || ArrayBuffer.isView(scanToCadColMajor))
    && scanToCadColMajor.length === 16;
  if (!hasTf) return [ux, uy, uz];

  const m = scanToCadColMajor;
  let ox;
  let oy;
  let oz;
  if (direction === "cad_to_scan") {
    // R^T * u (columns of column-major matrix become rows)
    ox = m[0] * ux + m[1] * uy + m[2] * uz;
    oy = m[4] * ux + m[5] * uy + m[6] * uz;
    oz = m[8] * ux + m[9] * uy + m[10] * uz;
  } else {
    // R * u
    ox = m[0] * ux + m[4] * uy + m[8] * uz;
    oy = m[1] * ux + m[5] * uy + m[9] * uz;
    oz = m[2] * ux + m[6] * uy + m[10] * uz;
  }
  const oLen = Math.hypot(ox, oy, oz);
  if (!Number.isFinite(oLen) || oLen < 1e-6) return [ux, uy, uz];
  return [ox / oLen, oy / oLen, oz / oLen];
}

/**
 * Map a unit STL viewing direction (+Z up) into a Three.js Y-up camera position & target
 * centered on the model while preserving relative zoom distance (`relDist = dist / maxDim`).
 */
export function computeCameraPoseFromStlDirection(dirStl, stlToView = MAT_WORLD_TO_VIEW, size = [80, 80, 80], relDist = 2.0) {
  if (!Array.isArray(dirStl) || dirStl.length < 3) return null;
  const dx = Number(dirStl[0]);
  const dy = Number(dirStl[1]);
  const dz = Number(dirStl[2]);
  if (!Number.isFinite(dx) || !Number.isFinite(dy) || !Number.isFinite(dz)) return null;

  const m = (Array.isArray(stlToView) || ArrayBuffer.isView(stlToView)) && stlToView.length === 16
    ? stlToView
    : MAT_WORLD_TO_VIEW;
  const vx = m[0] * dx + m[4] * dy + m[8] * dz;
  const vy = m[1] * dx + m[5] * dy + m[9] * dz;
  const vz = m[2] * dx + m[6] * dy + m[10] * dz;
  const vLen = Math.hypot(vx, vy, vz);
  if (!Number.isFinite(vLen) || vLen < 1e-6) return null;

  const s0 = Math.max(0, Number(size?.[0]) || 0);
  const s1 = Math.max(0, Number(size?.[1]) || 0);
  const s2 = Math.max(0, Number(size?.[2]) || 0);
  const maxDim = Math.max(s0, s1, s2, 30);
  const clampedRel = Number.isFinite(Number(relDist)) ? Math.max(0.6, Math.min(8, Number(relDist))) : 2.0;
  const dist = Math.max(maxDim * clampedRel, 45);
  const target = [0, s2 * 0.45, 0];
  return {
    position: [
      target[0] + (vx / vLen) * dist,
      target[1] + (vy / vLen) * dist,
      target[2] + (vz / vLen) * dist,
    ],
    target,
  };
}

function applyRigid4x4Point(m, p, inverse = false) {
  if (!inverse) {
    return [
      m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12],
      m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13],
      m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14],
    ];
  }
  const dx = p[0] - m[12];
  const dy = p[1] - m[13];
  const dz = p[2] - m[14];
  return [
    m[0] * dx + m[1] * dy + m[2] * dz,
    m[4] * dx + m[5] * dy + m[6] * dz,
    m[8] * dx + m[9] * dy + m[10] * dz,
  ];
}

/**
 * Transform a full viewport camera sync state (`camPosStl`, `targetStl`, `dirStl`, `upStl`, `relDist`)
 * between Raw Scan and Rebuilt CAD STL coordinate spaces.
 * When `alignedPair` is true (same-scale rigid SE(3)), transforms both 3D camera/target points and
 * basis vectors so switching tabs keeps exact framing, pan, zoom, angle, and top/bottom roll.
 */
export function transformViewSyncStateBetweenSpaces(
  state,
  scanToCadColMajor = null,
  { direction = "scan_to_cad", alignedPair = false } = {}
) {
  if (!state || !Array.isArray(state.dirStl) || state.dirStl.length < 3) return null;
  const nextDir = transformViewDirectionBetweenSpaces(state.dirStl, scanToCadColMajor, direction);
  if (!nextDir) return null;
  const nextUp = Array.isArray(state.upStl) && state.upStl.length >= 3
    ? transformViewDirectionBetweenSpaces(state.upStl, scanToCadColMajor, direction)
    : null;

  const hasTf = (Array.isArray(scanToCadColMajor) || ArrayBuffer.isView(scanToCadColMajor))
    && scanToCadColMajor.length === 16;
  const inv = direction === "cad_to_scan";
  const canUseRigidPoints = Boolean(
    alignedPair
    && hasTf
    && Array.isArray(state.camPosStl) && state.camPosStl.length >= 3
    && Array.isArray(state.targetStl) && state.targetStl.length >= 3
    && state.camPosStl.every(Number.isFinite)
    && state.targetStl.every(Number.isFinite)
  );

  if (canUseRigidPoints) {
    return {
      dirStl: nextDir,
      upStl: nextUp,
      camPosStl: applyRigid4x4Point(scanToCadColMajor, state.camPosStl, inv),
      targetStl: applyRigid4x4Point(scanToCadColMajor, state.targetStl, inv),
      relDist: state.relDist,
      useRigidPoints: true,
    };
  }
  return {
    dirStl: nextDir,
    upStl: nextUp,
    camPosStl: null,
    targetStl: null,
    relDist: state.relDist,
    useRigidPoints: false,
  };
}

/**
 * Compute Three.js Y-up camera position & orbit target from a synced STL camera state.
 * Preserves exact azimuth/roll even at straight Top / Bottom poles using `upStl`,
 * and uses exact rigid point mapping (`camPosStl`, `targetStl`) for same-scale aligned pairs.
 */
export function computeCameraPoseFromSyncState(syncedState, stlToView = MAT_WORLD_TO_VIEW, size = [80, 80, 80]) {
  if (!syncedState || !Array.isArray(syncedState.dirStl) || syncedState.dirStl.length < 3) return null;
  const m = (Array.isArray(stlToView) || ArrayBuffer.isView(stlToView)) && stlToView.length === 16
    ? stlToView
    : MAT_WORLD_TO_VIEW;

  const mapVec = (v) => {
    const vx = m[0] * v[0] + m[4] * v[1] + m[8] * v[2];
    const vy = m[1] * v[0] + m[5] * v[1] + m[9] * v[2];
    const vz = m[2] * v[0] + m[6] * v[1] + m[10] * v[2];
    const len = Math.hypot(vx, vy, vz);
    if (!Number.isFinite(len) || len < 1e-6) return null;
    return [vx / len, vy / len, vz / len];
  };

  let dirView = mapVec(syncedState.dirStl);
  if (!dirView) return null;

  // Near Top or Bottom poles, preserve exact 360° screen roll/azimuth from transformed camera screen-up vector
  const horizLen = Math.hypot(dirView[0], dirView[2]);
  if (horizLen < 0.015 && Array.isArray(syncedState.upStl) && syncedState.upStl.length >= 3) {
    const upView = mapVec(syncedState.upStl);
    if (upView) {
      const sign = dirView[1] >= 0 ? -1 : 1;
      const hx = sign * upView[0];
      const hz = sign * upView[2];
      const hNorm = Math.hypot(hx, hz);
      if (hNorm > 1e-4) {
        const eps = Math.max(horizLen, 0.002);
        const rx = (hx / hNorm) * eps;
        const ry = dirView[1] >= 0 ? Math.sqrt(Math.max(0, 1 - eps * eps)) : -Math.sqrt(Math.max(0, 1 - eps * eps));
        const rz = (hz / hNorm) * eps;
        dirView = [rx, ry, rz];
      }
    }
  }

  if (
    syncedState.useRigidPoints
    && Array.isArray(syncedState.camPosStl) && syncedState.camPosStl.length >= 3
    && Array.isArray(syncedState.targetStl) && syncedState.targetStl.length >= 3
  ) {
    const target = applyRigid4x4Point(m, syncedState.targetStl, false);
    const rawPos = applyRigid4x4Point(m, syncedState.camPosStl, false);
    const dist = Math.max(
      Math.hypot(rawPos[0] - target[0], rawPos[1] - target[1], rawPos[2] - target[2]),
      10
    );
    return {
      position: [
        target[0] + dirView[0] * dist,
        target[1] + dirView[1] * dist,
        target[2] + dirView[2] * dist,
      ],
      target,
    };
  }

  const s0 = Math.max(0, Number(size?.[0]) || 0);
  const s1 = Math.max(0, Number(size?.[1]) || 0);
  const s2 = Math.max(0, Number(size?.[2]) || 0);
  const maxDim = Math.max(s0, s1, s2, 30);
  const clampedRel = Number.isFinite(Number(syncedState.relDist))
    ? Math.max(0.6, Math.min(8, Number(syncedState.relDist)))
    : 2.0;
  const dist = Math.max(maxDim * clampedRel, 45);
  const target = [0, s2 * 0.45, 0];
  return {
    position: [
      target[0] + dirView[0] * dist,
      target[1] + dirView[1] * dist,
      target[2] + dirView[2] * dist,
    ],
    target,
  };
}

/**
 * Decide whether the rig's phone camera head + elevation angle arc should be shown.
 * Hides them once the scan mesh is complete unless the rig is actively scanning, moving, or under AI control.
 */
export function shouldShowRigCameraIndicator({
  scan_complete = false,
  scanning = false,
  ai_active = false,
  busy = false,
  platter_only = false,
} = {}) {
  if (platter_only) return false;
  if (ai_active || scanning || busy) return true;
  if (scan_complete) return false;
  return true;
}

/**
 * Decide whether an incoming rig status snapshot is strictly older than the latest rendered snapshot.
 * Allows missing sequences (legacy payloads) and new epochs (server restart / controller reset).
 */
export function isStaleRigSnapshot(incomingRig, currentRig) {
  if (!incomingRig || !currentRig || incomingRig === currentRig) return false;
  const inSeq = Number(incomingRig.status_seq);
  const curSeq = Number(currentRig.status_seq);
  if (!Number.isFinite(inSeq) || !Number.isFinite(curSeq)) return false;
  const inEpoch = String(incomingRig.status_epoch || "");
  const curEpoch = String(currentRig.status_epoch || "");
  if (inEpoch && curEpoch && inEpoch !== curEpoch) return false;
  return inSeq < curSeq;
}

/**
 * Resolve whether an arriving `frame_added` photo pose should override the 3D rig arm/phone position.
 * While a rig is connected, live rig telemetry owns the arm pose so pipelined uploads never pull it backward.
 */
export function resolveRigOverlayPoseOverride(rigSnapshot, framePose) {
  if (rigSnapshot?.connected) return null;
  if (!framePose || (framePose.turntable_deg == null && framePose.arm_deg == null)) return null;
  return {
    turntable_deg: Number(framePose.turntable_deg) || 0,
    arm_deg: Number(framePose.arm_deg ?? 25),
  };
}

/**
 * Resolve visual dimensions (mm) for the 3D turntable & camera position overlay.
 */
export function resolveRigVisualDimensions(matPreset = "standard", rigProfile = "") {
  const mat = String(matPreset || "standard").trim().toLowerCase();
  const prof = String(rigProfile || "").trim().toLowerCase();
  if (mat === "xl_450" || prof === "xl_450") {
    return { key: "xl_450", platterRadiusMm: 225, innerRadiusMm: 192, armRadiusMm: 315, pivotHeightMm: 95, label: "AutoRig XL" };
  }
  if (mat === "macro") {
    return { key: "macro", platterRadiusMm: 60, innerRadiusMm: 46, armRadiusMm: 165, pivotHeightMm: 55, label: "Macro Mat" };
  }
  return { key: "standard", platterRadiusMm: 101, innerRadiusMm: 82, armRadiusMm: 220, pivotHeightMm: 70, label: "Compact Rig" };
}

/**
 * Build a lightweight, low-poly 3D turntable platter + iPhone camera head at the rig's current angle.
 * Matches `computeFrustumOrbitPosition()` identically: `armAzimuthGroup.rotation.y = -az`,
 * `armElevGroup.rotation.z = +el`.
 */
export function createScanRigLayer(
  threeMod,
  {
    onUpdate = null,
    platterOnly = false,
    rafFn = (cb) => (typeof requestAnimationFrame === "function" ? requestAnimationFrame(cb) : setTimeout(() => cb(Date.now()), 16)),
    cancelRafFn = (id) => (typeof cancelAnimationFrame === "function" ? cancelAnimationFrame(id) : clearTimeout(id)),
    nowFn = () => (typeof performance !== "undefined" && performance.now ? performance.now() : Date.now()),
  } = {}
) {
  const root = new threeMod.Group();
  root.visible = false;
  root.renderOrder = 1;

  const armAzimuthGroup = new threeMod.Group();
  const armElevGroup = new threeMod.Group();
  root.add(armAzimuthGroup);
  armAzimuthGroup.add(armElevGroup);

  let platterGroup = null;
  let trackGroup = null;
  let cameraHeadGroup = null;
  let currentDimKey = "";
  let accentMats = [];
  let fovMat = null;
  let cameraIndicatorVisible = !platterOnly;

  let curAzDeg = 0;
  let curElDeg = 25;
  let targetAzDeg = 0;
  let targetElDeg = 25;
  let startAzDeg = 0;
  let startElDeg = 25;
  let animStartMs = 0;
  let animDurMs = 200;
  let animLinear = false;
  let animRafId = null;
  let lastPose = {
    turntable_deg: 0,
    arm_deg: 25,
    mat_preset: "standard",
    rig_profile: "",
    connected: false,
    busy: false,
    ai_active: false,
    scanning: false,
    scan_complete: false,
    platter_only: Boolean(platterOnly),
    show_platter: false,
  };

  function disposeGroup(grp) {
    if (!grp) return;
    const seenGeo = new Set();
    const seenMat = new Set();
    const walk = (obj) => {
      if (obj.geometry && !seenGeo.has(obj.geometry)) {
        seenGeo.add(obj.geometry);
        obj.geometry.dispose?.();
      }
      if (obj.material) {
        const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
        for (const m of mats) {
          if (m && !seenMat.has(m)) {
            seenMat.add(m);
            m.dispose?.();
          }
        }
      }
      for (const ch of obj.children || []) walk(ch);
    };
    walk(grp);
  }

  function applyAngles(azDeg, elDeg) {
    const azRad = ((Number(azDeg) || 0) * Math.PI) / 180;
    const elRad = ((Number(elDeg) || 0) * Math.PI) / 180;
    armAzimuthGroup.rotation.y = -azRad;
    armElevGroup.rotation.z = elRad;
  }

  function applyAccentColor(aiActive, busy) {
    const hex = aiActive ? 0xa855f7 : (busy ? 0xf59e0b : 0x22d3ee);
    for (const m of accentMats) {
      m?.color?.setHex?.(hex);
    }
    if (fovMat) {
      fovMat.color?.setHex?.(hex);
      fovMat.opacity = aiActive ? 0.16 : 0.10;
    }
  }

  function rebuildGeometry(dims) {
    if (platterGroup) { root.remove(platterGroup); disposeGroup(platterGroup); }
    if (trackGroup) { armAzimuthGroup.remove(trackGroup); disposeGroup(trackGroup); }
    if (cameraHeadGroup) { armElevGroup.remove(cameraHeadGroup); disposeGroup(cameraHeadGroup); }
    accentMats = [];
    fovMat = null;

    const { platterRadiusMm: pR, innerRadiusMm: inR, armRadiusMm: aR } = dims;

    // 1. Platter disk (top at y = -0.6 so zero z-fighting with y = 0 meshes)
    platterGroup = new threeMod.Group();
    const deckMat = new threeMod.MeshStandardMaterial({
      color: 0x0f172a,
      roughness: 0.85,
      metalness: 0.15,
      transparent: true,
      opacity: 0.62,
    });
    const deck = new threeMod.Mesh(new threeMod.CylinderGeometry(pR, pR, 4.0, 48), deckMat);
    deck.position.set(0, -2.6, 0);
    platterGroup.add(deck);

    const outerRingMat = new threeMod.MeshBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.65 });
    accentMats.push(outerRingMat);
    const outerRing = new threeMod.Mesh(new threeMod.RingGeometry(pR - 2.0, pR + 1.2, 64), outerRingMat);
    outerRing.rotation.x = -Math.PI / 2;
    outerRing.position.set(0, -0.5, 0);
    platterGroup.add(outerRing);

    const innerRingMat = new threeMod.MeshBasicMaterial({ color: 0x38bdf8, transparent: true, opacity: 0.35 });
    const innerRing = new threeMod.Mesh(new threeMod.RingGeometry(inR - 1.2, inR, 64), innerRingMat);
    innerRing.rotation.x = -Math.PI / 2;
    innerRing.position.set(0, -0.48, 0);
    platterGroup.add(innerRing);

    // 24 radial 15° tick segments around the rim
    if (threeMod.BufferGeometry && threeMod.BufferAttribute && threeMod.LineSegments && threeMod.LineBasicMaterial) {
      const tickPos = new Float32Array(24 * 2 * 3);
      for (let i = 0; i < 24; i += 1) {
        const ang = (i * 15 * Math.PI) / 180;
        const r0 = i % 6 === 0 ? pR - 12 : pR - 6;
        const o = i * 6;
        tickPos[o] = r0 * Math.cos(ang);
        tickPos[o + 1] = -0.42;
        tickPos[o + 2] = r0 * Math.sin(ang);
        tickPos[o + 3] = (pR + 2) * Math.cos(ang);
        tickPos[o + 4] = -0.42;
        tickPos[o + 5] = (pR + 2) * Math.sin(ang);
      }
      const tickGeom = new threeMod.BufferGeometry();
      tickGeom.setAttribute("position", new threeMod.BufferAttribute(tickPos, 3));
      const ticks = new threeMod.LineSegments(
        tickGeom,
        new threeMod.LineBasicMaterial({ color: 0x64748b, transparent: true, opacity: 0.55 })
      );
      platterGroup.add(ticks);
    }

    // 0° index marker wedge at +X
    const zeroMat = new threeMod.MeshBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.9 });
    accentMats.push(zeroMat);
    const zeroMarker = new threeMod.Mesh(new threeMod.BoxGeometry(10, 1.8, 4.5), zeroMat);
    zeroMarker.position.set(pR + 4, -0.4, 0);
    platterGroup.add(zeroMarker);

    // Subtle grounded base ring underneath (y = -10)
    const baseMat = new threeMod.MeshBasicMaterial({ color: 0x334155, transparent: true, opacity: 0.35 });
    const baseRing = new threeMod.Mesh(new threeMod.TorusGeometry(pR * 0.72, 1.5, 8, 48), baseMat);
    baseRing.rotation.x = Math.PI / 2;
    baseRing.position.set(0, -10, 0);
    platterGroup.add(baseRing);

    root.add(platterGroup);

    // 2. 0°–85° elevation arc the camera travels along
    trackGroup = new threeMod.Group();
    if (threeMod.BufferGeometry && threeMod.BufferAttribute && threeMod.Line && threeMod.LineBasicMaterial) {
      const segs = 32;
      const arcPos = new Float32Array((segs + 1) * 3);
      for (let i = 0; i <= segs; i += 1) {
        const rad = ((i / segs) * 85 * Math.PI) / 180;
        arcPos[i * 3] = aR * Math.cos(rad);
        arcPos[i * 3 + 1] = aR * Math.sin(rad);
        arcPos[i * 3 + 2] = 0;
      }
      const arcGeom = new threeMod.BufferGeometry();
      arcGeom.setAttribute("position", new threeMod.BufferAttribute(arcPos, 3));
      const arcMat = new threeMod.LineBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.42 });
      accentMats.push(arcMat);
      trackGroup.add(new threeMod.Line(arcGeom, arcMat));
    }
    armAzimuthGroup.add(trackGroup);

    // 3. Camera head + FOV aim cone. The arm itself is not drawn, because it hides the scan.
    cameraHeadGroup = new threeMod.Group();
    // Stylized landscape iPhone body at (aR, 0, 0) facing -X toward platter center
    const phoneBodyMat = new threeMod.MeshStandardMaterial({ color: 0x1e293b, roughness: 0.35, metalness: 0.65 });
    const phoneBody = new threeMod.Mesh(new threeMod.BoxGeometry(6, 18, 36), phoneBodyMat);
    phoneBody.position.set(aR, 0, 0);
    cameraHeadGroup.add(phoneBody);

    const lensMat = new threeMod.MeshBasicMaterial({ color: 0x22d3ee });
    accentMats.push(lensMat);
    const lensRing = new threeMod.Mesh(new threeMod.TorusGeometry(4.2, 0.9, 8, 24), lensMat);
    lensRing.rotation.y = Math.PI / 2;
    lensRing.position.set(aR - 3.6, 2, -6);
    cameraHeadGroup.add(lensRing);

    // Translucent FOV cone pointing from camera head toward platter center (-X)
    const coneLen = Math.max(40, aR * 0.62);
    fovMat = new threeMod.MeshBasicMaterial({
      color: 0x22d3ee,
      transparent: true,
      opacity: 0.10,
      depthWrite: false,
      wireframe: false,
    });
    const coneGeom = new threeMod.ConeGeometry(Math.max(18, coneLen * 0.28), coneLen, 4, 1, true);
    coneGeom.rotateZ(-Math.PI / 2); // tip at -X? wait: Cone tip is +Y, rotateZ(-PI/2) puts tip at +X (camera), base toward -X (part)
    const fovCone = new threeMod.Mesh(coneGeom, fovMat);
    fovCone.position.set(aR - 4 - coneLen * 0.5, 0, 0);
    cameraHeadGroup.add(fovCone);

    armElevGroup.add(cameraHeadGroup);
    if (trackGroup) trackGroup.visible = cameraIndicatorVisible;
    if (cameraHeadGroup) cameraHeadGroup.visible = cameraIndicatorVisible;
    currentDimKey = dims.key;
  }

  function stopAnim() {
    if (animRafId !== null) {
      cancelRafFn(animRafId);
      animRafId = null;
    }
  }

  function stepAnim(now) {
    animRafId = null;
    const ts = Number.isFinite(now) ? now : nowFn();
    const rawT = animDurMs > 0 ? Math.max(0, Math.min(1, (ts - animStartMs) / animDurMs)) : 1;
    const eased = animLinear ? rawT : (1 - ((1 - rawT) ** 3));
    curAzDeg = startAzDeg + (targetAzDeg - startAzDeg) * eased;
    curElDeg = startElDeg + (targetElDeg - startElDeg) * eased;
    applyAngles(curAzDeg, curElDeg);
    onUpdate?.();
    if (rawT < 1) {
      animRafId = rafFn(stepAnim);
    }
  }

  function shortestAngleDeltaDeg(fromDeg, toDeg) {
    const raw = ((((toDeg - fromDeg + 180) % 360) + 360) % 360) - 180;
    return Math.abs(toDeg - fromDeg) < 1e-4 ? 0 : raw;
  }

  function setPose(pose = {}, { immediate = false } = {}) {
    const merged = { ...lastPose, ...(pose || {}) };
    const nextAz = Number.isFinite(Number(merged.turntable_deg)) ? Number(merged.turntable_deg) : curAzDeg;
    const nextEl = Math.max(0, Math.min(85, Number.isFinite(Number(merged.arm_deg)) ? Number(merged.arm_deg) : curElDeg));
    merged.turntable_deg = nextAz;
    merged.arm_deg = nextEl;
    lastPose = merged;

    const dims = resolveRigVisualDimensions(merged.mat_preset, merged.rig_profile);
    if (dims.key !== currentDimKey) {
      rebuildGeometry(dims);
    }
    cameraIndicatorVisible = shouldShowRigCameraIndicator({
      scan_complete: Boolean(merged.scan_complete),
      scanning: Boolean(merged.scanning),
      ai_active: Boolean(merged.ai_active),
      busy: Boolean(merged.busy),
      platter_only: Boolean(platterOnly || merged.platter_only),
    });
    if (trackGroup) trackGroup.visible = cameraIndicatorVisible;
    if (cameraHeadGroup) cameraHeadGroup.visible = cameraIndicatorVisible;
    applyAccentColor(Boolean(merged.ai_active), Boolean(merged.busy));

    // Shortest angular path for turntable azimuth interpolation (handles any unwrapped angle cleanly)
    const deltaAz = shortestAngleDeltaDeg(curAzDeg, nextAz);

    if (immediate || (Math.abs(deltaAz) < 0.05 && Math.abs(nextEl - curElDeg) < 0.05)) {
      stopAnim();
      curAzDeg = nextAz;
      curElDeg = nextEl;
      targetAzDeg = nextAz;
      targetElDeg = nextEl;
      applyAngles(curAzDeg, curElDeg);
      onUpdate?.();
      return;
    }
    // If already smoothly animating to this exact target pose, let the current tween finish seamlessly
    if (
      animRafId !== null
      && Math.abs(shortestAngleDeltaDeg(targetAzDeg, nextAz)) < 0.05
      && Math.abs(nextEl - targetElDeg) < 0.05
    ) {
      onUpdate?.();
      return;
    }
    stopAnim();
    startAzDeg = curAzDeg;
    startElDeg = curElDeg;
    targetAzDeg = curAzDeg + deltaAz;
    targetElDeg = nextEl;
    animStartMs = nowFn();
    const isLiveStream = Boolean(merged.busy);
    animLinear = isLiveStream;
    animDurMs = isLiveStream ? 75 : 180;
    animRafId = rafFn(stepAnim);
  }

  function setVisible(visible) {
    root.visible = Boolean(visible);
    onUpdate?.();
  }

  function dispose() {
    stopAnim();
    if (platterGroup) { root.remove(platterGroup); disposeGroup(platterGroup); platterGroup = null; }
    if (trackGroup) { armAzimuthGroup.remove(trackGroup); disposeGroup(trackGroup); trackGroup = null; }
    if (cameraHeadGroup) { armElevGroup.remove(cameraHeadGroup); disposeGroup(cameraHeadGroup); cameraHeadGroup = null; }
    accentMats = [];
    fovMat = null;
    currentDimKey = "";
  }

  return {
    group: root,
    armAzimuthGroup,
    armElevGroup,
    setPose,
    setVisible,
    isVisible: () => Boolean(root.visible),
    isCameraIndicatorVisible: () => Boolean(root.visible && cameraIndicatorVisible),
    getState: () => ({
      ...lastPose,
      curAzDeg,
      curElDeg,
      dimKey: currentDimKey,
      visible: Boolean(root.visible),
      cameraIndicatorVisible: Boolean(cameraIndicatorVisible),
    }),
    dispose,
  };
}

/**
 * Pre-allocated pooled live-mesh layer (`MAX_FACES = 80_000`, `MAX_VERTS = 160_000`).
 * Updates in-place via TypedArray `.set()` + `setDrawRange` with zero per-frame GPU buffer reallocation.
 */
export function createLiveMeshStreamLayer(
  threeMod,
  { maxVerts = LIVE_MESH_MAX_VERTS, maxFaces = LIVE_MESH_MAX_FACES, color = 0x93c5fd } = {}
) {
  const positions = new Float32Array(maxVerts * 3);
  const normals = new Float32Array(maxVerts * 3);
  const indices = new Uint32Array(maxFaces * 3);

  const geom = new threeMod.BufferGeometry();
  const posAttr = new threeMod.BufferAttribute(positions, 3);
  const normAttr = new threeMod.BufferAttribute(normals, 3);
  const idxAttr = new threeMod.BufferAttribute(indices, 1);
  if (typeof posAttr.setUsage === "function" && threeMod.DynamicDrawUsage !== undefined) {
    posAttr.setUsage(threeMod.DynamicDrawUsage);
    normAttr.setUsage(threeMod.DynamicDrawUsage);
    idxAttr.setUsage(threeMod.DynamicDrawUsage);
  }
  geom.setAttribute("position", posAttr);
  geom.setAttribute("normal", normAttr);
  geom.setIndex(idxAttr);
  geom.setDrawRange(0, 0);

  const mat = new threeMod.MeshStandardMaterial({
    ...MESH_SURFACE,
    color,
    transparent: true,
    opacity: 0.92,
  });
  const mesh = new threeMod.Mesh(geom, mat);
  mesh.visible = false;
  mesh.renderOrder = 2;

  let liveHasFramed = false;
  let lastVertCount = 0;
  let lastFaceCount = 0;

  function update(
    osmbArrayBuffer,
    { getStlToViewMatrix, existingStlToView = null, hadMesh = false, colorHex = null, opacity = 0.92 } = {}
  ) {
    const parsed = parseViewportMeshBinary(osmbArrayBuffer);
    const vCount = Math.min(parsed.vertexCount, maxVerts);
    const fCount = Math.min(parsed.faceCount, maxFaces);
    if (vCount === 0 || fCount === 0) {
      return { ok: false, vertexCount: 0, faceCount: 0, shouldFrame: false, stlToView: existingStlToView, size: null, box: null };
    }

    const bounds = parsed.origBounds;
    const minArr = [bounds[0], bounds[1], bounds[2]];
    const maxArr = [bounds[3], bounds[4], bounds[5]];
    const size = [
      Math.max(0, maxArr[0] - minArr[0]),
      Math.max(0, maxArr[1] - minArr[1]),
      Math.max(0, maxArr[2] - minArr[2]),
    ];

    let tfArray = existingStlToView;
    if (!tfArray && typeof getStlToViewMatrix === "function") {
      tfArray = getStlToViewMatrix(minArr, maxArr);
    }

    const srcVerts = parsed.vertices;
    if (Array.isArray(tfArray) && tfArray.length === 16) {
      const m0 = tfArray[0], m1 = tfArray[1], m2 = tfArray[2];
      const m4 = tfArray[4], m5 = tfArray[5], m6 = tfArray[6];
      const m8 = tfArray[8], m9 = tfArray[9], m10 = tfArray[10];
      const m12 = tfArray[12], m13 = tfArray[13], m14 = tfArray[14];
      for (let i = 0; i < vCount; i += 1) {
        const o = i * 3;
        const vx = srcVerts[o];
        const vy = srcVerts[o + 1];
        const vz = srcVerts[o + 2];
        positions[o] = m0 * vx + m4 * vy + m8 * vz + m12;
        positions[o + 1] = m1 * vx + m5 * vy + m9 * vz + m13;
        positions[o + 2] = m2 * vx + m6 * vy + m10 * vz + m14;
      }
    } else {
      positions.set(srcVerts.subarray(0, vCount * 3), 0);
    }

    // Copy indices safely, clamping any out-of-range vertex references if truncated
    const srcIdx = parsed.indices;
    if (parsed.vertexCount <= maxVerts) {
      indices.set(srcIdx.subarray(0, fCount * 3), 0);
    } else {
      let writeFaces = 0;
      for (let f = 0; f < fCount; f += 1) {
        const o = f * 3;
        const a = srcIdx[o];
        const b = srcIdx[o + 1];
        const c = srcIdx[o + 2];
        if (a < vCount && b < vCount && c < vCount) {
          const wo = writeFaces * 3;
          indices[wo] = a;
          indices[wo + 1] = b;
          indices[wo + 2] = c;
          writeFaces += 1;
        }
      }
      lastFaceCount = writeFaces;
      geom.setDrawRange(0, writeFaces * 3);
      posAttr.needsUpdate = true;
      idxAttr.needsUpdate = true;
      geom.computeVertexNormals();
      normAttr.needsUpdate = true;
      if (typeof geom.computeBoundingSphere === "function") geom.computeBoundingSphere();
      mesh.visible = writeFaces > 0;
      if (colorHex !== null && mat.color?.setHex) mat.color.setHex(colorHex);
      mat.opacity = opacity;
      lastVertCount = vCount;
      const shouldFrame = !hadMesh && !liveHasFramed;
      if (shouldFrame) liveHasFramed = true;
      return {
        ok: true,
        vertexCount: vCount,
        faceCount: writeFaces,
        shouldFrame,
        stlToView: tfArray,
        size,
        origBounds: bounds,
      };
    }

    lastVertCount = vCount;
    lastFaceCount = fCount;
    geom.setDrawRange(0, fCount * 3);
    posAttr.needsUpdate = true;
    idxAttr.needsUpdate = true;
    geom.computeVertexNormals();
    normAttr.needsUpdate = true;
    if (typeof geom.computeBoundingSphere === "function") geom.computeBoundingSphere();
    mesh.visible = true;
    if (colorHex !== null && mat.color?.setHex) mat.color.setHex(colorHex);
    mat.opacity = opacity;

    const shouldFrame = !hadMesh && !liveHasFramed;
    if (shouldFrame) liveHasFramed = true;
    return {
      ok: true,
      vertexCount: vCount,
      faceCount: fCount,
      shouldFrame,
      stlToView: tfArray,
      size,
      origBounds: bounds,
    };
  }

  function clear() {
    lastVertCount = 0;
    lastFaceCount = 0;
    liveHasFramed = false;
    geom.setDrawRange(0, 0);
    mesh.visible = false;
    mat.opacity = 0.92;
  }

  function dispose() {
    clear();
    geom.dispose();
    mat.dispose();
  }

  return {
    mesh,
    maxVerts,
    maxFaces,
    positions,
    indices,
    update,
    clear,
    dispose,
    isVisible: () => mesh.visible && lastFaceCount > 0,
    hasFramed: () => liveHasFramed,
    counts: () => ({ vertexCount: lastVertCount, faceCount: lastFaceCount }),
  };
}

/**
 * Instanced cyan camera frustum markers around the scan turntable (`MAX_FRUSTUMS = 256`).
 */
export function createCameraFrustumRingLayer(
  threeMod,
  { maxFrustums = CAMERA_FRUSTUM_MAX_COUNT, color = 0x22d3ee, opacity = 0.45 } = {}
) {
  const geom = new threeMod.ConeGeometry(8, 16, 4, 1, true);
  geom.rotateX(Math.PI / 2); // align cone apex/base along +Z for lookAt
  const mat = new threeMod.MeshBasicMaterial({
    color,
    transparent: true,
    opacity,
    wireframe: true,
    depthWrite: false,
  });
  const instanced = new threeMod.InstancedMesh(geom, mat, maxFrustums);
  instanced.count = 0;
  instanced.visible = false;
  instanced.renderOrder = 3;
  instanced.frustumCulled = false;

  const dummy = new threeMod.Object3D();
  const target = new threeMod.Vector3(0, 35, 0);

  function addFrustum({ turntable_deg = 0, arm_deg = 25, radius_mm = 220 } = {}) {
    if (instanced.count >= maxFrustums) return instanced.count;
    const [x, y, z] = computeFrustumOrbitPosition({ turntable_deg, arm_deg, radius_mm });
    dummy.position.set(x, y, z);
    dummy.lookAt(target);
    dummy.updateMatrix();
    instanced.setMatrixAt(instanced.count, dummy.matrix);
    instanced.count += 1;
    instanced.visible = true;
    if (instanced.instanceMatrix) instanced.instanceMatrix.needsUpdate = true;
    return instanced.count;
  }

  function clear() {
    instanced.count = 0;
    instanced.visible = false;
    if (instanced.instanceMatrix) instanced.instanceMatrix.needsUpdate = true;
  }

  function dispose() {
    clear();
    geom.dispose();
    mat.dispose();
  }

  return {
    mesh: instanced,
    maxFrustums,
    addFrustum,
    clear,
    dispose,
    count: () => instanced.count,
  };
}

function _lruGet(map, key) {
  if (!map.has(key)) return null;
  const val = map.get(key);
  map.delete(key);
  map.set(key, val);
  return val;
}

function _lruSet(map, key, val) {
  if (map.has(key)) map.delete(key);
  map.set(key, val);
  while (map.size > MAX_VIEWPORT_MESH_CACHE) {
    const oldest = map.keys().next().value;
    map.delete(oldest);
  }
}

export function invalidateViewportMeshCache(pathPrefix = "") {
  if (!pathPrefix) {
    viewportMeshCache.clear();
    return;
  }
  for (const key of Array.from(viewportMeshCache.keys())) {
    if (key.startsWith(pathPrefix)) viewportMeshCache.delete(key);
  }
}

/**
 * Map a session or CAD-job STL artifact URL to its fast gzipped indexed `OSMB` endpoint.
 * Returns `null` for non-STL or non-standard URLs (which fall back to `STLLoader`).
 */
export function artifactUrlToViewportMeshUrl(rawUrl) {
  if (!rawUrl || typeof rawUrl !== "string") return null;
  let pathname = rawUrl;
  try {
    const origin = typeof location !== "undefined" && location?.origin ? location.origin : "http://127.0.0.1";
    pathname = new URL(rawUrl, origin).pathname;
  } catch {
    return null;
  }
  if (!pathname.toLowerCase().endsWith(".stl")) return null;
  const sessionMatch = pathname.match(/^(\/api\/sessions\/[^/]+)\/artifacts\/([^/]+\.stl)$/i);
  if (sessionMatch) return `${sessionMatch[1]}/viewport-mesh/${sessionMatch[2]}`;
  const jobMatch = pathname.match(/^(\/api\/cad-agent\/jobs\/[^/]+)\/artifacts\/([^/]+\.stl)$/i);
  if (jobMatch) return `${jobMatch[1]}/viewport-mesh/${jobMatch[2]}`;
  return null;
}

/**
 * Parse a binary little-endian `OSMB` indexed viewport mesh (36-byte header + vertices + indices).
 */
export function parseViewportMeshBinary(arrayBuffer) {
  if (!(arrayBuffer instanceof ArrayBuffer) || arrayBuffer.byteLength < 36) {
    throw new Error("Invalid OSMB viewport mesh buffer");
  }
  const bytes = new Uint8Array(arrayBuffer, 0, 4);
  if (bytes[0] !== 0x4f || bytes[1] !== 0x53 || bytes[2] !== 0x4d || bytes[3] !== 0x42) {
    throw new Error("Invalid OSMB magic header");
  }
  const dv = new DataView(arrayBuffer);
  const vertexCount = dv.getUint32(4, true);
  const faceCount = dv.getUint32(8, true);
  const vertsOffset = 36;
  const idxOffset = vertsOffset + vertexCount * 12;
  const expectedBytes = idxOffset + faceCount * 12;
  if (arrayBuffer.byteLength !== expectedBytes) {
    throw new Error(`OSMB byte length mismatch (got ${arrayBuffer.byteLength}, expected ${expectedBytes})`);
  }
  const origBounds = [
    dv.getFloat32(12, true),
    dv.getFloat32(16, true),
    dv.getFloat32(20, true),
    dv.getFloat32(24, true),
    dv.getFloat32(28, true),
    dv.getFloat32(32, true),
  ];
  let vertices;
  let indices;
  if (_IS_LITTLE_ENDIAN) {
    vertices = new Float32Array(arrayBuffer, vertsOffset, vertexCount * 3);
    indices = new Uint32Array(arrayBuffer, idxOffset, faceCount * 3);
  } else {
    vertices = new Float32Array(vertexCount * 3);
    for (let i = 0; i < vertexCount * 3; i += 1) vertices[i] = dv.getFloat32(vertsOffset + i * 4, true);
    indices = new Uint32Array(faceCount * 3);
    for (let i = 0; i < faceCount * 3; i += 1) indices[i] = dv.getUint32(idxOffset + i * 4, true);
  }
  return { vertexCount, faceCount, origBounds, vertices, indices };
}

function buildGeometryFromCacheEntry(entry, threeMod, stlLoaderCtor) {
  if (entry.kind === "osmb") {
    const { vertices, indices, origBounds } = entry.parsed;
    const geom = new threeMod.BufferGeometry();
    // Copy slices into fresh TypedArrays so preTransform/stlToView never mutate cached buffers
    geom.setAttribute("position", new threeMod.BufferAttribute(new Float32Array(vertices), 3));
    geom.setIndex(new threeMod.BufferAttribute(new Uint32Array(indices), 1));
    return { geom, origBounds };
  }
  const geom = new stlLoaderCtor().parse(entry.buffer);
  return { geom, origBounds: null };
}

async function fetchViewportMeshEntry(path, { force = false } = {}) {
  const cached = _lruGet(viewportMeshCache, path);
  if (!force && cached) {
    return { entry: cached, source: "cache" };
  }
  const fastUrl = artifactUrlToViewportMeshUrl(path);
  if (fastUrl) {
    const headers = {};
    if (cached?.kind === "osmb" && cached.etag) headers["If-None-Match"] = cached.etag;
    try {
      const res = await fetch(fastUrl, { credentials: "same-origin", headers });
      if (res.status === 304 && cached) {
        return { entry: cached, source: "304" };
      }
      if (res.ok) {
        const buf = await res.arrayBuffer();
        const parsed = parseViewportMeshBinary(buf);
        const entry = {
          kind: "osmb",
          etag: res.headers.get("ETag") || "",
          origFaces: Number(res.headers.get("X-OrbitScan-Orig-Faces") || parsed.faceCount),
          previewFaces: Number(res.headers.get("X-OrbitScan-Preview-Faces") || parsed.faceCount),
          decimated: res.headers.get("X-OrbitScan-Decimated") === "1",
          parsed,
        };
        _lruSet(viewportMeshCache, path, entry);
        return { entry, source: "osmb" };
      }
    } catch {
      // Fall back transparently to raw STL endpoint
    }
  }
  const stlHeaders = {};
  if (cached?.kind === "stl" && cached.etag) stlHeaders["If-None-Match"] = cached.etag;
  const stlRes = await fetch(path, { credentials: "same-origin", headers: stlHeaders });
  if (stlRes.status === 304 && cached) {
    return { entry: cached, source: "304" };
  }
  if (!stlRes.ok) {
    throw new Error(`HTTP ${stlRes.status}`);
  }
  const buffer = await stlRes.arrayBuffer();
  const entry = {
    kind: "stl",
    etag: stlRes.headers.get("ETag") || "",
    buffer,
  };
  _lruSet(viewportMeshCache, path, entry);
  return { entry, source: "stl" };
}

export function getThreeRuntime() {
  return { THREE, OrbitControls, STLLoader };
}

export function disposeObject3D(obj) {
  if (!obj) return;
  obj.traverse?.((child) => {
    if (child.geometry) child.geometry.dispose();
    if (child.material) {
      if (Array.isArray(child.material)) child.material.forEach((m) => m.dispose());
      else child.material.dispose();
    }
  });
}

// Matte satin: reads curvature without going dark (there is no environment map to reflect)
export const MESH_SURFACE = { metalness: 0.04, roughness: 0.58 };

/**
 * Pure camera reframing helper: preserves exact unit viewing direction while centering
 * target at [0, nextSize[2] * 0.45, 0] and scaling orbit distance proportionally.
 */
export function reframeCameraSameAngle(prevCamPos, prevTarget, prevSize, nextSize) {
  const fromGlobal = typeof globalThis !== "undefined" ? globalThis.OrbitScanMeshEdit?.reframeCameraSameAngle : null;
  if (typeof fromGlobal === "function") {
    return fromGlobal(prevCamPos, prevTarget, prevSize, nextSize);
  }
  const toVec3 = (v, fallback) => {
    if (Array.isArray(v) && v.length >= 3) {
      return [Number(v[0]) || 0, Number(v[1]) || 0, Number(v[2]) || 0];
    }
    if (v && typeof v === "object") {
      return [Number(v.x) || 0, Number(v.y) || 0, Number(v.z) || 0];
    }
    return fallback;
  };
  const cam = toVec3(prevCamPos, [0, 0, 0]);
  const tgt = toVec3(prevTarget, [0, 0, 0]);
  const pSize = toVec3(prevSize, [30, 30, 30]);
  const nSize = toVec3(nextSize, [30, 30, 30]);
  const prevMaxDim = Math.max(pSize[0], pSize[1], pSize[2], 30);
  const nextMaxDim = Math.max(nSize[0], nSize[1], nSize[2], 30);
  const nextTarget = [0, nSize[2] * 0.45, 0];

  const vx = cam[0] - tgt[0];
  const vy = cam[1] - tgt[1];
  const vz = cam[2] - tgt[2];
  const prevDist = Math.hypot(vx, vy, vz);
  if (!Number.isFinite(prevDist) || prevDist < 1e-6) {
    return {
      position: [nextMaxDim * 1.45, nextMaxDim * 1.15, nextMaxDim * 1.45],
      target: nextTarget,
    };
  }
  const dirX = vx / prevDist;
  const dirY = vy / prevDist;
  const dirZ = vz / prevDist;
  const nextDist = prevDist * (nextMaxDim / prevMaxDim);
  return {
    position: [
      nextTarget[0] + dirX * nextDist,
      nextTarget[1] + dirY * nextDist,
      nextTarget[2] + dirZ * nextDist,
    ],
    target: nextTarget,
  };
}

/**
 * Parse binary little-endian geometry and Float32 signed deviation buffers.
 * Strictly verifies matching X-OrbitScan-Mesh-Hash headers before returning arrays.
 */
export function parseDeviationBinary(geomBuf, valuesBuf, { geomHash = "", valuesHash = "", expectedHash = "" } = {}) {
  const gHash = String(geomHash || "").trim();
  const vHash = String(valuesHash || "").trim();
  const eHash = String(expectedHash || "").trim();
  if (gHash && vHash && gHash !== vHash) {
    throw new Error(`Deviation mesh hash mismatch (${gHash} vs ${vHash})`);
  }
  if (eHash && (!gHash || gHash !== eHash)) {
    throw new Error(`Deviation geometry hash mismatch (${gHash || "missing"} vs ${eHash})`);
  }
  if (eHash && (!vHash || vHash !== eHash)) {
    throw new Error(`Deviation values hash mismatch (${vHash || "missing"} vs ${eHash})`);
  }
  if (!(geomBuf instanceof ArrayBuffer) || geomBuf.byteLength < 8) {
    throw new Error("Invalid deviation geometry buffer");
  }
  if (!(valuesBuf instanceof ArrayBuffer)) {
    throw new Error("Invalid deviation values buffer");
  }
  const gView = new DataView(geomBuf);
  const vertexCount = gView.getUint32(0, true);
  const faceCount = gView.getUint32(4, true);
  const expectedGeomBytes = 8 + vertexCount * 12 + faceCount * 12;
  if (geomBuf.byteLength !== expectedGeomBytes) {
    throw new Error(
      `Deviation geometry byte length mismatch (got ${geomBuf.byteLength}, expected ${expectedGeomBytes})`
    );
  }
  const expectedValuesBytes = vertexCount * 4;
  if (valuesBuf.byteLength !== expectedValuesBytes) {
    throw new Error(
      `Deviation values byte length mismatch (got ${valuesBuf.byteLength}, expected ${expectedValuesBytes})`
    );
  }

  const vertices = new Float32Array(vertexCount * 3);
  let off = 8;
  for (let i = 0; i < vertexCount * 3; i += 1) {
    vertices[i] = gView.getFloat32(off, true);
    off += 4;
  }
  const indices = new Uint32Array(faceCount * 3);
  for (let i = 0; i < faceCount * 3; i += 1) {
    indices[i] = gView.getUint32(off, true);
    off += 4;
  }
  const vView = new DataView(valuesBuf);
  const values = new Float32Array(vertexCount);
  for (let i = 0; i < vertexCount; i += 1) {
    values[i] = vView.getFloat32(i * 4, true);
  }
  return {
    vertexCount,
    faceCount,
    vertices,
    indices,
    values,
    meshHash: gHash || vHash || eHash || "",
  };
}

/**
 * Diverging color map:
 * - Blue (--blue #3b82f6) for CAD recessed (-2T)
 * - Green (--green #10b981) within tolerance band (±T)
 * - Red (--red #ef4444) for CAD proud (+2T)
 */
export function signedDeviationToRgb(signedMm, tolMm = 0.5) {
  const t = Math.max(0.05, Number(tolMm) || 0.5);
  const d = Number(signedMm);
  const green = [0x10 / 255, 0xb9 / 255, 0x81 / 255];
  const red = [0xef / 255, 0x44 / 255, 0x44 / 255];
  const blue = [0x3b / 255, 0x82 / 255, 0xf6 / 255];
  if (!Number.isFinite(d) || Math.abs(d) <= t) {
    return green;
  }
  const frac = Math.min(1, (Math.abs(d) - t) / t);
  const target = d > 0 ? red : blue;
  return [
    green[0] + (target[0] - green[0]) * frac,
    green[1] + (target[1] - green[1]) * frac,
    green[2] + (target[2] - green[2]) * frac,
  ];
}

export function computeDeviationVertexColors(values, tolMm = 0.5) {
  const n = values?.length || 0;
  const colors = new Float32Array(n * 3);
  for (let i = 0; i < n; i += 1) {
    const [r, g, b] = signedDeviationToRgb(values[i], tolMm);
    colors[i * 3] = r;
    colors[i * 3 + 1] = g;
    colors[i * 3 + 2] = b;
  }
  return colors;
}

/** Map a unit normal vector in STL space (+Z up) to canonical OrbitScan face names. */
export function classifyFaceFromNormal(normalVec) {
  const nx = Number(normalVec?.[0] ?? normalVec?.x ?? 0);
  const ny = Number(normalVec?.[1] ?? normalVec?.y ?? 0);
  const nz = Number(normalVec?.[2] ?? normalVec?.z ?? 0);
  const ax = Math.abs(nx);
  const ay = Math.abs(ny);
  const az = Math.abs(nz);
  if (az >= ax && az >= ay) {
    return nz >= 0 ? { face: "top", label: "Top" } : { face: "bottom", label: "Bottom" };
  }
  if (ax >= ay && ax >= az) {
    return nx >= 0 ? { face: "right", label: "Right" } : { face: "left", label: "Left" };
  }
  return ny >= 0 ? { face: "back", label: "Back" } : { face: "front", label: "Front" };
}

/**
 * Compute camera position & target in Three.js view space (+Y up) looking straight at a canonical STL face.
 * Matches `stlToViewMatrix` mapping: `(x, y, z) -> (x - cx, z - zmin, cy - y)`.
 */
export function computeFaceCameraPose(faceKey, size = [80, 80, 80], { straightOn = false } = {}) {
  const key = String(faceKey || "front").trim().toLowerCase();
  const dirs = straightOn
    ? {
        top: [0.0, 1.0, 0.002],
        bottom: [0.0, -1.0, 0.002],
        front: [0.0, 0.0, 1.0],
        back: [0.0, 0.0, -1.0],
        left: [-1.0, 0.0, 0.0],
        right: [1.0, 0.0, 0.0],
      }
    : {
        top: [0.01, 1.0, 0.12],
        bottom: [0.01, -1.0, 0.12],
        front: [0.0, 0.18, 1.0],
        back: [0.0, 0.18, -1.0],
        left: [-1.0, 0.18, 0.0],
        right: [1.0, 0.18, 0.0],
      };
  const safeFace = Object.prototype.hasOwnProperty.call(dirs, key) ? key : "front";
  const raw = dirs[safeFace];
  const len = Math.hypot(raw[0], raw[1], raw[2]) || 1;
  const s0 = Math.max(0, Number(size?.[0]) || 80);
  const s1 = Math.max(0, Number(size?.[1]) || 80);
  const s2 = Math.max(0, Number(size?.[2]) || 80);
  const maxDim = Math.max(s0, s1, s2, 30);
  const dist = Math.max(maxDim * 1.9, 60);
  const targetY = s2 * 0.48;
  return {
    face: safeFace,
    position: [
      (raw[0] / len) * dist,
      targetY + (raw[1] / len) * dist,
      (raw[2] / len) * dist,
    ],
    target: [0, targetY, 0],
  };
}

/** Format exact signed deviation hover pill text & accent color. */
export function formatDeviationHover(signedMm, tolMm = 0.5, faceLabel = "Top") {
  const d = Number(signedMm) || 0;
  const t = Math.max(0.05, Number(tolMm) || 0.5);
  const sign = d >= 0 ? "+" : "";
  const signedText = `${sign}${d.toFixed(2)} mm`;
  if (Math.abs(d) <= t) {
    return {
      signedText,
      statusText: `Within ±${t.toFixed(2)} mm`,
      directionWord: "within tolerance",
      borderColor: "var(--green)",
      outOfBand: false,
      fullText: `${signedText} · Within ±${t.toFixed(2)} mm · ${faceLabel} face`,
    };
  }
  if (d > 0) {
    return {
      signedText,
      statusText: "CAD proud",
      directionWord: "proud",
      borderColor: "var(--red)",
      outOfBand: true,
      fullText: `${signedText} · CAD proud · ${faceLabel} face`,
    };
  }
  return {
    signedText,
    statusText: "CAD recessed",
    directionWord: "recessed",
    borderColor: "var(--blue)",
    outOfBand: true,
    fullText: `${signedText} · CAD recessed · ${faceLabel} face`,
  };
}

/** Build the pre-filled annotation prompt for click-a-face "Fix this area". */
export function buildHeatmapFixPrompt({ faceLabel = "Top", signedMm = 0, stlPoint = [0, 0, 0] } = {}) {
  const d = Number(signedMm) || 0;
  const sign = d >= 0 ? "+" : "";
  const dir = d > 0 ? "proud" : d < 0 ? "recessed" : "aligned";
  const px = Number(stlPoint?.[0] || 0).toFixed(1);
  const py = Number(stlPoint?.[1] || 0).toFixed(1);
  const pz = Number(stlPoint?.[2] || 0).toFixed(1);
  return `Fix ${faceLabel} face (${sign}${d.toFixed(2)} mm ${dir} of scan near [${px}, ${py}, ${pz}] mm) to match the scan surface.`;
}

/** Pure triangle vertex/edge snapping helper for 2-point caliper measurement. */
export function snapPointOnTriangle(hitPt, vA, vB, vC, vertexThresh = 2.0, edgeThresh = 1.5, freeSurface = false) {
  const toArr = (p) => (Array.isArray(p) ? p : [p.x, p.y, p.z]);
  const pt = toArr(hitPt);
  if (freeSurface || !vA || !vB || !vC) {
    return { point: pt, mode: "free" };
  }
  const verts = [toArr(vA), toArr(vB), toArr(vC)];
  let bestV = null;
  let bestVDist = Infinity;
  for (const v of verts) {
    const d = Math.hypot(pt[0] - v[0], pt[1] - v[1], pt[2] - v[2]);
    if (d < bestVDist) {
      bestVDist = d;
      bestV = v;
    }
  }
  if (bestV && bestVDist <= vertexThresh) {
    return { point: bestV, mode: "vertex" };
  }
  const closestOnSeg = (p, a, b) => {
    const abx = b[0] - a[0];
    const aby = b[1] - a[1];
    const abz = b[2] - a[2];
    const lenSq = abx * abx + aby * aby + abz * abz;
    if (lenSq < 1e-12) return a;
    const t = Math.max(0, Math.min(1, ((p[0] - a[0]) * abx + (p[1] - a[1]) * aby + (p[2] - a[2]) * abz) / lenSq));
    return [a[0] + abx * t, a[1] + aby * t, a[2] + abz * t];
  };
  const edges = [
    [verts[0], verts[1]],
    [verts[1], verts[2]],
    [verts[2], verts[0]],
  ];
  let bestE = null;
  let bestEDist = Infinity;
  for (const [a, b] of edges) {
    const q = closestOnSeg(pt, a, b);
    const d = Math.hypot(pt[0] - q[0], pt[1] - q[1], pt[2] - q[2]);
    if (d < bestEDist) {
      bestEDist = d;
      bestE = q;
    }
  }
  if (bestE && bestEDist <= edgeThresh) {
    return { point: bestE, mode: "edge" };
  }
  return { point: pt, mode: "free" };
}

/**
 * Decide whether the raw scan ghost overlay may be safely aligned over the CAD heatmap.
 * Skips/disables the ghost when scales do not match (`alignedPair === false`, e.g., uncalibrated 2x scan).
 */
export function resolveHeatmapGhostOverlay(cadModel, scanUrl, opacity = 0.35) {
  if (!scanUrl) {
    return { enabled: false, url: "", opacity: 0, preTransform: null, reason: "No raw scan available" };
  }
  if (cadModel?.alignedPair && Array.isArray(cadModel.scanToCadColMajor) && cadModel.scanToCadColMajor.length === 16) {
    return {
      enabled: true,
      url: scanUrl,
      opacity: Math.max(0, Math.min(1, Number(opacity) || 0)),
      preTransform: cadModel.scanToCadColMajor,
      reason: "",
    };
  }
  return {
    enabled: false,
    url: "",
    opacity: 0,
    preTransform: null,
    reason: "Scan overlay disabled (scale mismatch)",
  };
}

/** Per-(sessionId, cadKey, scanKey) cache & in-flight dedupe for GET /api/sessions/{sid}/cad-view-alignment. */
export const cadViewAlignmentCache = new Map();
export const cadViewAlignmentInflight = new Map();

export function cadViewAlignmentCacheKey(sessionId, cadKey, scanKey) {
  return `${sessionId || ""}|${cadKey || ""}|${scanKey || ""}`;
}

export function cachedViewAlignmentFor(sessionId, cadKey, scanKey) {
  if (!sessionId || !cadKey) return null;
  if (scanKey) {
    const exact = cadViewAlignmentCache.get(cadViewAlignmentCacheKey(sessionId, cadKey, scanKey));
    if (exact !== undefined) return exact;
  }
  const fallback = cadViewAlignmentCache.get(cadViewAlignmentCacheKey(sessionId, cadKey, ""));
  return fallback !== undefined ? fallback : null;
}

/**
 * Return true when a `view_alignment` payload applies to the raw scan STL displayed in the viewer.
 * Rejects `scan_canonical.stl` (an internal rotated CAD-agent working copy never displayed in the browser).
 */
export function isViewAlignmentUsableForScan(va, expectedScanFile = "") {
  if (!va || typeof va !== "object") return false;
  const sf = String(va.scan_file || "").trim().toLowerCase();
  if (sf === "scan_canonical.stl") return false;
  const exp = String(expectedScanFile || "").trim().toLowerCase();
  if (exp && sf && sf !== exp) {
    // Allow legacy cached print_ready_cad_mm/calibrated_part_mm pair only if not explicitly canonical
    const sameRawFamily = new Set(["calibrated_part_mm.stl", "print_ready_cad_mm.stl"]);
    if (!(sameRawFamily.has(sf) && sameRawFamily.has(exp))) return false;
  }
  return true;
}

/**
 * Pure alignment decision for CAD vs Raw Scan switching:
 * - Never trusts `scan_canonical.stl` alignment (which is already rotated into CAD space).
 * - Prefers live `/cad-view-alignment` / `/cad-deviation-mesh` `cachedVa` whenever `cachedVer >= devVer`
 *   or when `devVa` does not match the displayed raw scan file.
 * - Ignores crooked legacy `grade === "FAIL"` `cad_to_scan_transform` and canonical-space transforms.
 */
export function computeCadModelAlignment(deviationObj, cachedVa, matrixOps, { scanFileName = "" } = {}) {
  const { parseRigid4x4, invertRigid4x4, rowMajorToColMajor } = matrixOps;
  const dev = deviationObj && typeof deviationObj === "object" ? deviationObj : null;
  const rawDevVa = dev?.view_alignment && typeof dev.view_alignment === "object" ? dev.view_alignment : null;
  const devUsedCanonical =
    String(rawDevVa?.scan_file || "").trim().toLowerCase() === "scan_canonical.stl"
    || String(dev?.scan_path || "").trim().toLowerCase().endsWith("scan_canonical.stl");
  const devVa = isViewAlignmentUsableForScan(rawDevVa, scanFileName) ? rawDevVa : null;
  const usableCachedVa = isViewAlignmentUsableForScan(cachedVa, scanFileName)
    ? cachedVa
    : (isViewAlignmentUsableForScan(cachedVa, "") ? cachedVa : null);

  const devVer = Number(devVa?.alignment_version || 0);
  const cachedVer = Number(usableCachedVa?.alignment_version || 0);
  const viewAlignment = (usableCachedVa && (!devVa || cachedVer >= devVer))
    ? usableCachedVa
    : (devVa || usableCachedVa || null);

  const rigidFromVa = viewAlignment?.same_scale ? parseRigid4x4(viewAlignment.scan_to_cad_rigid) : null;
  const rotFromVa = viewAlignment ? parseRigid4x4(viewAlignment.scan_to_cad_rotation) : null;
  if (rigidFromVa) {
    return {
      scanToCadColMajor: rowMajorToColMajor(rigidFromVa),
      alignedPair: true,
      keepCamera: true,
      keepAngle: false,
      needsViewAlignmentFetch: false,
    };
  }
  if (rotFromVa) {
    return {
      scanToCadColMajor: rowMajorToColMajor(rotFromVa),
      alignedPair: false,
      keepCamera: false,
      keepAngle: true,
      needsViewAlignmentFetch: false,
    };
  }
  const gradeUpper = String(dev?.grade || "").trim().toUpperCase();
  const parsedLegacy = !devUsedCanonical && gradeUpper !== "FAIL"
    ? parseRigid4x4(dev?.cad_to_scan_transform)
    : null;
  if (parsedLegacy) {
    return {
      scanToCadColMajor: rowMajorToColMajor(invertRigid4x4(parsedLegacy)),
      alignedPair: true,
      keepCamera: true,
      keepAngle: false,
      needsViewAlignmentFetch: !usableCachedVa,
    };
  }
  return {
    scanToCadColMajor: null,
    alignedPair: false,
    keepCamera: false,
    keepAngle: true,
    needsViewAlignmentFetch: !usableCachedVa,
  };
}

/** Camera and orbit target of a viewport that shows no model yet. */
export const DEFAULT_CAMERA_POSITION = Object.freeze([140, 120, 140]);
export const DEFAULT_CAMERA_TARGET = Object.freeze([0, 0, 0]);

/** One orbitable STL viewport. Each instance owns its scene, mesh, caliper points, heatmap and GPU resources. */
export function createOrbit3DViewport({
  containerId,
  statusId,
  readoutId,
  measureBtnId,
  clearBtnId,
  emptyOverlayId = null,
  snapHintId = null,
  meshColor,
  emptyStatus,
  measureHint,
  onCaliperMeasured = null,
  onRequestScalePopover = null,
  onApplyTrueDistance = null,
  onMeasureModeChange = null,
  onMeasureStart = null,
  onMeshLoaded = null,
  onHeatmapHover = null,
  onHeatmapPick = null,
  onFrame = null,
  onUserOrbit = null,
  enableRigOverlay = false,
  rigPlatterOnly = false,
  enableViewCube = true,
  stlToViewMatrixFn = null,
  reframeFn = null,
  toastFn = showToast,
}) {
  const container = document.getElementById(containerId);
  const statusEl = document.getElementById(statusId);
  const readout = document.getElementById(readoutId);
  const measureBtn = document.getElementById(measureBtnId);
  const clearBtn = document.getElementById(clearBtnId);
  const emptyOverlay = emptyOverlayId ? document.getElementById(emptyOverlayId) : null;
  const snapHintEl = snapHintId ? document.getElementById(snapHintId) : null;

  const getStlToViewMatrix = (minArr, maxArr) => {
    const fn = stlToViewMatrixFn || globalThis.OrbitScanMeshEdit?.stlToViewMatrix;
    return fn(minArr, maxArr);
  };
  const getReframe = (cam, tgt, pSize, nSize) => {
    const fn = reframeFn || reframeCameraSameAngle;
    return fn(cam, tgt, pSize, nSize);
  };

  let scene = null;
  let camera = null;
  let renderer = null;
  let controls = null;
  let grid = null;
  let measureGroup = null;
  let snapReticle = null;
  let raycaster = null;
  let resizeObserver = null;
  let activeMesh = null;
  let liveMeshLayer = null;
  let frustumLayer = null;
  let rigLayer = null;
  let viewCube = null;
  let pendingSyncedView = null;
  let rigUserOverride = null; // null = auto, true = pinned on, false = pinned off
  let rigFramedDimKey = "";
  let activeCrossFade = null;
  let fadeOutMesh = null;
  let heatmapMesh = null;
  let heatmapData = null;
  let heatmapTolMm = 0.5;
  let scanGhostMesh = null;
  let scanGhostSeq = 0;
  let scanGhostOpacity = 0.35;
  let sectionAxis = "off";
  let sectionFraction = 0.5;
  let sectionFlip = false;
  let activeClipPlanes = [];
  let measureMode = false;
  let measurePts = [];
  let measureStlPts = [];
  let shownBox = null; // the model's bounds in the STL file
  let shownSize = null; // the model's [dx, dy, dz] extents in STL coordinates
  let stlToView = null; // column-major matrix from the STL file to the scene
  let changes = null; // the preview of an edit, drawn instead of the model
  let changesSeq = 0;
  let shownKey = null; // the model on screen
  let loadedKey = null; // the model on screen or on its way
  let pendingLoad = null; // asked for before Three.js was ready
  let loadSeq = 0; // only the newest request may change the scene
  let unavailable = "";
  let pointerDownPos = null;
  const frameListeners = new Set();

  const setStatus = (text) => {
    statusEl.textContent = unavailable || text;
  };
  const setEmpty = (empty) => {
    if (emptyOverlay) emptyOverlay.style.display = empty ? "flex" : "none";
  };

  function updateSnapHint(text, badgeCls = "") {
    if (!snapHintEl) return;
    if (!text) {
      snapHintEl.hidden = true;
      snapHintEl.replaceChildren();
      return;
    }
    snapHintEl.hidden = false;
    if (badgeCls) {
      const badge = document.createElement("span");
      badge.className = `badge ${badgeCls}`;
      badge.textContent = text;
      snapHintEl.replaceChildren(badge);
    } else {
      snapHintEl.textContent = text;
    }
  }

  function setUnavailable(reason) {
    unavailable = reason;
    setStatus(reason);
  }

  function render() {
    if (!renderer) return;
    controls.update();
    onFrame?.();
    renderer.render(scene, camera);
    if (viewCube && camera) {
      viewCube.update(camera.quaternion);
    }
    for (const fn of frameListeners) {
      try {
        fn();
      } catch {
        // isolate frame subscribers from the render loop
      }
    }
  }

  function resize() {
    const { clientWidth: w, clientHeight: h } = container;
    if (!renderer || !w || !h) return; // hidden tab
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    renderer.setSize(w, h);
    render(); // resizing clears the canvas
  }

  function removeFromScene(obj) {
    obj.removeFromParent();
    disposeObject3D(obj);
  }

  function cancelCrossFade() {
    if (activeCrossFade) {
      const cf = activeCrossFade;
      activeCrossFade = null;
      cf.cancel();
    }
    if (fadeOutMesh) {
      removeFromScene(fadeOutMesh);
      fadeOutMesh = null;
    }
    if (activeMesh?.material) {
      activeMesh.material.transparent = false;
      activeMesh.material.opacity = 1;
      activeMesh.material.needsUpdate = true;
    }
  }

  /** Take the model out of the scene without drawing: the caller adds the next model or renders itself. */
  function detachMesh() {
    cancelCrossFade();
    detachChanges();
    if (activeMesh) removeFromScene(activeMesh);
    activeMesh = null;
    shownKey = null;
  }

  function removeMesh() {
    detachMesh();
    render();
  }

  function clearLiveMesh() {
    if (liveMeshLayer) {
      liveMeshLayer.clear();
      render();
    }
  }

  function updateLiveMesh(osmbArrayBuffer, opts = {}) {
    if (!scene || !THREE || !liveMeshLayer) return false;
    try {
      const stage = String(opts?.stage || "hull").toLowerCase();
      const isHull = stage === "hull";
      const hadMesh = Boolean(activeMesh || heatmapMesh);
      const lockedTf = isHull && !activeMesh && !heatmapMesh ? Array.from(MAT_WORLD_TO_VIEW) : stlToView;
      const res = liveMeshLayer.update(osmbArrayBuffer, {
        getStlToViewMatrix,
        existingStlToView: lockedTf,
        hadMesh,
        colorHex: isHull ? 0x38bdf8 : meshColor,
        opacity: isHull ? 0.84 : 0.92,
      });
      if (!res.ok) return false;
      setEmpty(false);
      if (res.stlToView && (!stlToView || (isHull && !activeMesh && !heatmapMesh))) {
        stlToView = res.stlToView;
      }
      if (!shownSize && res.size) {
        shownSize = res.size;
      }
      if (res.origBounds && !shownBox) {
        shownBox = new THREE.Box3(
          new THREE.Vector3(res.origBounds[0], res.origBounds[1], res.origBounds[2]),
          new THREE.Vector3(res.origBounds[3], res.origBounds[4], res.origBounds[5])
        );
      }
      if (res.shouldFrame && res.size && camera && controls) {
        const rigDim = rigLayer?.isVisible?.()
          ? resolveRigVisualDimensions(rigLayer.getState().mat_preset, rigLayer.getState().rig_profile)
          : null;
        const maxDim = Math.max(...res.size, rigDim ? rigDim.platterRadiusMm * 1.4 : 0, 30);
        camera.position.set(maxDim * 1.45, maxDim * 1.05, maxDim * 1.45);
        controls.target.set(0, Math.max(res.size[2] * 0.45, 20), 0);
        controls.update();
      }
      if (opts?.stage) {
        setStatus(`Live preview (${res.faceCount.toLocaleString()} tris)`);
      }
      render();
      return true;
    } catch {
      return false;
    }
  }

  function setRigPose(pose = {}) {
    if (!rigLayer) return false;
    const prevVisible = rigLayer.isVisible();
    rigLayer.setPose(pose);
    const shouldAutoShow = Boolean(
      pose?.connected || pose?.scanning || pose?.ai_active || pose?.show_platter
    );
    if (rigUserOverride === null) {
      rigLayer.setVisible(shouldAutoShow);
    } else {
      rigLayer.setVisible(rigUserOverride);
    }
    const st = rigLayer.getState();
    const isNowVis = rigLayer.isVisible();
    if (isNowVis && !activeMesh && !heatmapMesh && !liveMeshLayer?.isVisible?.() && camera && controls) {
      if (!prevVisible || st.dimKey !== rigFramedDimKey) {
        const dims = resolveRigVisualDimensions(st.mat_preset, st.rig_profile);
        const r = dims.armRadiusMm;
        camera.position.set(r * 1.45, r * 0.95, r * 1.45);
        controls.target.set(0, dims.pivotHeightMm * 0.45, 0);
        controls.update();
        rigFramedDimKey = st.dimKey;
      }
    }
    if (isNowVis) setEmpty(false);
    render();
    return true;
  }

  function setRigVisible(visible, { userOverride = false } = {}) {
    if (userOverride) rigUserOverride = Boolean(visible);
    if (!rigLayer) return false;
    rigLayer.setVisible(Boolean(visible));
    if (visible && !activeMesh && !heatmapMesh && !liveMeshLayer?.isVisible?.() && camera && controls) {
      const st = rigLayer.getState();
      const dims = resolveRigVisualDimensions(st.mat_preset, st.rig_profile);
      const r = dims.armRadiusMm;
      camera.position.set(r * 1.45, r * 0.95, r * 1.45);
      controls.target.set(0, dims.pivotHeightMm * 0.45, 0);
      controls.update();
      rigFramedDimKey = st.dimKey;
      setEmpty(false);
    }
    render();
    return rigLayer.isVisible();
  }

  function addCameraFrustum(pose = {}) {
    if (!scene || !THREE || !frustumLayer) return 0;
    const count = frustumLayer.addFrustum(pose);
    setEmpty(false);
    render();
    return count;
  }

  function clearCameraFrustums() {
    if (!frustumLayer) return;
    frustumLayer.clear();
    render();
  }

  function viewToStlPoint(viewPt) {
    if (!THREE || !stlToView) return [viewPt.x, viewPt.y, viewPt.z];
    const inv = new THREE.Matrix4().fromArray(stlToView).invert();
    const p = viewPt.clone().applyMatrix4(inv);
    return [Number(p.x.toFixed(4)), Number(p.y.toFixed(4)), Number(p.z.toFixed(4))];
  }

  /** Where a pointer touches the model on screen: the Three.js hit, or null. */
  function pickAt(ev) {
    const targetObj = heatmapMesh || changes?.result || activeMesh;
    if (!targetObj || !renderer || !raycaster) return null;
    const rect = renderer.domElement.getBoundingClientRect();
    raycaster.setFromCamera(
      new THREE.Vector2(
        ((ev.clientX - rect.left) / rect.width) * 2 - 1,
        -((ev.clientY - rect.top) / rect.height) * 2 + 1
      ),
      camera
    );
    return raycaster.intersectObject(targetObj, false)[0] || null;
  }

  function computeSnappedHit(ev) {
    const hit = pickAt(ev);
    if (!hit) return null;
    const geom = hit.object?.geometry;
    const posAttr = geom?.getAttribute?.("position");
    if (!posAttr || !hit.face) {
      return { point: hit.point.clone(), mode: "free", hit };
    }
    const vA = new THREE.Vector3().fromBufferAttribute(posAttr, hit.face.a);
    const vB = new THREE.Vector3().fromBufferAttribute(posAttr, hit.face.b);
    const vC = new THREE.Vector3().fromBufferAttribute(posAttr, hit.face.c);
    hit.object.localToWorld(vA);
    hit.object.localToWorld(vB);
    hit.object.localToWorld(vC);
    const camDist = camera ? camera.position.distanceTo(hit.point) : 100;
    const vertexThresh = Math.max(0.8, camDist * 0.015);
    const edgeThresh = Math.max(0.5, camDist * 0.01);
    const snapped = snapPointOnTriangle(
      [hit.point.x, hit.point.y, hit.point.z],
      [vA.x, vA.y, vA.z],
      [vB.x, vB.y, vB.z],
      [vC.x, vC.y, vC.z],
      vertexThresh,
      edgeThresh,
      Boolean(ev.shiftKey)
    );
    return {
      point: new THREE.Vector3(snapped.point[0], snapped.point[1], snapped.point[2]),
      mode: snapped.mode,
      hit,
    };
  }

  function updateSnapReticle(snapped) {
    if (!snapReticle || !camera) return;
    if (!measureMode || !snapped) {
      snapReticle.visible = false;
      return;
    }
    snapReticle.visible = true;
    snapReticle.position.copy(snapped.point);
    const scale = Math.max(0.7, camera.position.distanceTo(snapped.point) * 0.012);
    snapReticle.scale.setScalar(scale);
    snapReticle.quaternion.copy(camera.quaternion);
    const colorHex = snapped.mode === "vertex" ? 0x22d3ee : snapped.mode === "edge" ? 0xf59e0b : 0xe2e8f0;
    snapReticle.material.color.setHex(colorHex);
    if (snapped.mode === "vertex") updateSnapHint("Snap: Vertex", "b-a");
    else if (snapped.mode === "edge") updateSnapHint("Snap: Edge", "b-warn");
    else updateSnapHint("Free surface", "b-muted");
  }

  function detachChanges() {
    changesSeq += 1;
    if (!changes) return;
    changes.group.removeFromParent();
    changes.group.children.forEach((mesh) => mesh.material.dispose());
    changes.result.geometry.dispose();
    changes = null;
    if (activeMesh && !heatmapMesh) activeMesh.visible = true;
  }

  function clearChanges() {
    detachChanges();
    render();
  }

  /**
   * Show an edited STL over the model it was made from: what was taken away in red, what was added in green.
   */
  async function showChanges(url) {
    detachChanges();
    const seq = changesSeq;
    const geom = await new STLLoader().loadAsync(cacheBustUrl(url));
    if (seq !== changesSeq || !activeMesh) {
      geom.dispose();
      return false;
    }
    geom.applyMatrix4(new THREE.Matrix4().fromArray(stlToView)); // the same place as the model, not centered again
    computeViewportNormals(geom, THREE);

    const behind = { polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 4 };
    const depthOnly = { colorWrite: false };
    const added = { stencilWrite: true, stencilRef: 1 };
    const surface = MESH_SURFACE;
    const layers = [
      [activeMesh.geometry, new THREE.MeshBasicMaterial(depthOnly)],
      [geom, new THREE.MeshBasicMaterial({ ...depthOnly, ...behind, ...added, stencilZPass: THREE.ReplaceStencilOp })],
      [geom, new THREE.MeshStandardMaterial({ ...surface, ...added, color: meshColor, stencilFunc: THREE.NotEqualStencilFunc })],
      [geom, new THREE.MeshStandardMaterial({ ...surface, ...added, color: 0x10b981, stencilFunc: THREE.EqualStencilFunc })],
      [activeMesh.geometry, new THREE.MeshBasicMaterial({ ...behind, color: 0xef4444, transparent: true, opacity: 0.45, depthWrite: false })],
    ].map(([geometry, material], i) => {
      const mesh = new THREE.Mesh(geometry, material);
      mesh.renderOrder = i + 1;
      return mesh;
    });
    layers[2].onBeforeRender = () => renderer.clearDepth();
    const group = new THREE.Group();
    group.add(...layers);
    scene.add(group);
    activeMesh.visible = false;
    changes = { group, result: layers[2] };
    return true;
  }

  function applySectionClipping() {
    if (!renderer || !THREE) return;
    if (sectionAxis === "off" || !heatmapMesh) {
      activeClipPlanes = [];
      renderer.localClippingEnabled = false;
    } else {
      const box = new THREE.Box3().setFromObject(heatmapMesh);
      const axisKey = sectionAxis === "x" ? "x" : sectionAxis === "y" ? "z" : "y"; // Three Y is STL Z
      const minV = box.min[axisKey];
      const maxV = box.max[axisKey];
      const cut = minV + (maxV - minV) * Math.max(0, Math.min(1, sectionFraction));
      const sign = sectionFlip ? 1 : -1;
      const normal = new THREE.Vector3(
        axisKey === "x" ? sign : 0,
        axisKey === "y" ? sign : 0,
        axisKey === "z" ? sign : 0
      );
      const plane = new THREE.Plane(normal, -sign * cut);
      activeClipPlanes = [plane];
      renderer.localClippingEnabled = true;
    }
    if (heatmapMesh?.material) {
      heatmapMesh.material.clippingPlanes = activeClipPlanes;
      heatmapMesh.material.needsUpdate = true;
    }
    if (scanGhostMesh?.material) {
      scanGhostMesh.material.clippingPlanes = activeClipPlanes;
      scanGhostMesh.material.needsUpdate = true;
    }
    render();
  }

  function detachScanGhost() {
    scanGhostSeq += 1;
    if (scanGhostMesh) {
      removeFromScene(scanGhostMesh);
      scanGhostMesh = null;
    }
  }

  function clearScanGhost() {
    detachScanGhost();
    render();
  }

  function detachHeatmap() {
    detachScanGhost();
    if (heatmapMesh) {
      removeFromScene(heatmapMesh);
      heatmapMesh = null;
    }
    heatmapData = null;
    sectionAxis = "off";
    sectionFraction = 0.5;
    sectionFlip = false;
    activeClipPlanes = [];
    if (renderer) renderer.localClippingEnabled = false;
    if (activeMesh && !changes) activeMesh.visible = true;
    onHeatmapHover?.(null);
  }

  function clearHeatmap() {
    detachHeatmap();
    render();
  }

  function setHeatmapData({ vertices, indices, values, meshHash = "", tolMm = 0.5, resetOrigin = false }) {
    if (!scene || !THREE) return false;
    if (heatmapMesh) {
      removeFromScene(heatmapMesh);
      heatmapMesh = null;
    }
    heatmapTolMm = Math.max(0.05, Number(tolMm) || 0.5);
    const geom = new THREE.BufferGeometry();
    geom.setAttribute("position", new THREE.BufferAttribute(new Float32Array(vertices), 3));
    geom.setIndex(new THREE.BufferAttribute(new Uint32Array(indices), 1));
    const colors = computeDeviationVertexColors(values, heatmapTolMm);
    geom.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    geom.computeBoundingBox();

    const shouldResetOrigin = !stlToView || Boolean(resetOrigin);
    if (shouldResetOrigin) {
      const { min, max } = geom.boundingBox;
      shownBox = geom.boundingBox.clone();
      shownSize = [max.x - min.x, max.y - min.y, max.z - min.z];
      stlToView = getStlToViewMatrix(min.toArray(), max.toArray());
    }
    geom.applyMatrix4(new THREE.Matrix4().fromArray(stlToView));
    geom.computeVertexNormals();

    const mat = new THREE.MeshStandardMaterial({
      ...MESH_SURFACE,
      vertexColors: true,
      side: THREE.DoubleSide,
      clippingPlanes: activeClipPlanes,
    });
    heatmapMesh = new THREE.Mesh(geom, mat);
    scene.add(heatmapMesh);
    const hadActive = Boolean(activeMesh);
    if (activeMesh) activeMesh.visible = false;
    setEmpty(false);
    heatmapData = { values, meshHash };
    if ((Boolean(resetOrigin) || !hadActive) && Array.isArray(shownSize) && camera && controls) {
      const synced = pendingSyncedView
        ? computeCameraPoseFromSyncState(
            pendingSyncedView,
            stlToView || Array.from(MAT_WORLD_TO_VIEW),
            shownSize
          )
        : null;
      if (synced) {
        pendingSyncedView = null;
        snapCameraPose(synced.position, synced.target);
      } else {
        const maxDim = Math.max(...shownSize, 30);
        camera.position.set(maxDim * 1.45, maxDim * 1.15, maxDim * 1.45);
        controls.target.set(0, shownSize[2] * 0.45, 0);
        controls.update();
      }
    }
    applySectionClipping();
    render();
    return true;
  }

  function setHeatmapTolerance(tolMm) {
    heatmapTolMm = Math.max(0.05, Number(tolMm) || 0.5);
    if (!heatmapMesh || !heatmapData) return;
    const colors = computeDeviationVertexColors(heatmapData.values, heatmapTolMm);
    heatmapMesh.geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    heatmapMesh.geometry.attributes.color.needsUpdate = true;
    render();
  }

  async function setScanGhost(rawUrl, { opacity = 0.35, preTransform = null } = {}) {
    scanGhostOpacity = Math.max(0, Math.min(1, Number(opacity) || 0));
    detachScanGhost();
    if (!rawUrl || !scene || !THREE || !STLLoader) return false;
    const seq = ++scanGhostSeq;
    const path = new URL(rawUrl, location.origin).pathname;
    try {
      const { entry } = await fetchViewportMeshEntry(path, { force: false });
      if (seq !== scanGhostSeq || !(heatmapMesh || activeMesh)) {
        return false;
      }
      const { geom } = buildGeometryFromCacheEntry(entry, THREE, STLLoader);
      if (Array.isArray(preTransform) && preTransform.length === 16) {
        geom.applyMatrix4(new THREE.Matrix4().fromArray(preTransform));
      }
      if (stlToView) {
        geom.applyMatrix4(new THREE.Matrix4().fromArray(stlToView));
      }
      geom.computeVertexNormals();
      const mat = new THREE.MeshStandardMaterial({
        color: 0xe2e8f0,
        metalness: 0.0,
        roughness: 0.75,
        transparent: true,
        opacity: scanGhostOpacity,
        depthWrite: false,
        side: THREE.DoubleSide,
        clippingPlanes: activeClipPlanes,
      });
      scanGhostMesh = new THREE.Mesh(geom, mat);
      scanGhostMesh.visible = scanGhostOpacity > 0.005;
      scanGhostMesh.renderOrder = 4;
      scene.add(scanGhostMesh);
      render();
      return true;
    } catch {
      return false;
    }
  }

  function setScanGhostOpacity(opacity) {
    scanGhostOpacity = Math.max(0, Math.min(1, Number(opacity) || 0));
    if (scanGhostMesh?.material) {
      scanGhostMesh.material.opacity = scanGhostOpacity;
      scanGhostMesh.visible = scanGhostOpacity > 0.005;
      scanGhostMesh.material.needsUpdate = true;
      render();
    }
  }

  function setSectionPlane(axis = "off", fraction = 0.5, flip = false) {
    sectionAxis = ["x", "y", "z"].includes(String(axis).toLowerCase()) ? String(axis).toLowerCase() : "off";
    sectionFraction = Math.max(0, Math.min(1, Number(fraction)));
    sectionFlip = Boolean(flip);
    applySectionClipping();
  }

  function sampleHeatmapAtHit(hit) {
    if (!hit || !heatmapData || !hit.face || !heatmapMesh) return null;
    const vals = heatmapData.values;
    const a = hit.face.a;
    const b = hit.face.b;
    const c = hit.face.c;
    const va = vals[a];
    const vb = vals[b];
    const vc = vals[c];
    if (!Number.isFinite(va) || !Number.isFinite(vb) || !Number.isFinite(vc)) return null;
    const signedMm = (va + vb + vc) / 3;
    // Transform normal back to STL space (+Z up)
    const nView = hit.face.normal.clone();
    let stlNormal = [nView.x, -nView.z, nView.y];
    if (stlToView) {
      const m = new THREE.Matrix4().fromArray(stlToView).invert();
      const nm = new THREE.Matrix3().setFromMatrix4(m);
      const nStl = nView.clone().applyMatrix3(nm).normalize();
      stlNormal = [nStl.x, nStl.y, nStl.z];
    }
    const { face, label } = classifyFaceFromNormal(stlNormal);
    const stlPoint = viewToStlPoint(hit.point);
    return {
      signedMm,
      tolMm: heatmapTolMm,
      face,
      faceLabel: label,
      stlPoint,
    };
  }

  function clearMeasurements() {
    measurePts = [];
    measureStlPts = [];
    while (measureGroup?.children.length) removeFromScene(measureGroup.children[0]);
    readout.style.display = "none";
    readout.replaceChildren();
    clearBtn.style.display = "none";
    if (measureMode) {
      updateSnapHint("Click Point A · Snaps to vertices/edges (hold Shift for free surface)");
    } else {
      updateSnapHint("");
    }
    onCaliperMeasured?.(null);
  }

  function addMeasurePoint(ev) {
    if (!measureMode) return;
    const snapped = computeSnappedHit(ev);
    if (!snapped) return;
    const pt = snapped.point.clone();
    const stlPt = viewToStlPoint(pt);
    if (measurePts.length >= 2) clearMeasurements();
    measurePts.push(pt);
    measureStlPts.push(stlPt);
    const dot = new THREE.Mesh(
      new THREE.SphereGeometry(Math.max(0.8, camera.position.length() * 0.006), 16, 16),
      new THREE.MeshBasicMaterial({ color: 0x22d3ee })
    );
    dot.position.copy(pt);
    measureGroup.add(dot);

    readout.style.display = "flex";
    clearBtn.style.display = "inline-block";
    if (measurePts.length === 1) {
      readout.textContent = "Point A locked — click Point B to measure (mm)";
      updateSnapHint("Click Point B to measure · Esc to cancel");
      return;
    }
    const [p1, p2] = measurePts;
    const [stlA, stlB] = measureStlPts;
    measureGroup.add(
      new THREE.Line(
        new THREE.BufferGeometry().setFromPoints([p1, p2]),
        new THREE.LineBasicMaterial({ color: 0x22d3ee })
      )
    );
    const dist = p1.distanceTo(p2);
    const dx = Math.abs(p2.x - p1.x);
    const dy = Math.abs(p2.z - p1.z);
    const dz = Math.abs(p2.y - p1.y);
    const payload = { dist, pointA: stlA, pointB: stlB, dx, dy, dz };

    const strong = document.createElement("b");
    strong.style.fontVariantNumeric = "tabular-nums";
    strong.textContent = `A → B: ${dist.toFixed(1)} mm`;
    const deltaSpan = document.createElement("span");
    deltaSpan.className = "caliper-deltas";
    deltaSpan.textContent = `(ΔX ${dx.toFixed(1)} · ΔY ${dy.toFixed(1)} · ΔZ ${dz.toFixed(1)})`;

    const children = [strong, deltaSpan];
    if (typeof onRequestScalePopover === "function" || typeof onApplyTrueDistance === "function") {
      const inlineInput = document.createElement("input");
      inlineInput.type = "number";
      inlineInput.step = "0.01";
      inlineInput.min = "0.1";
      inlineInput.placeholder = "True mm";
      inlineInput.id = "caliperInlineTrueMm";
      inlineInput.className = "caliper-inline-input";
      inlineInput.setAttribute("data-testid", "caliper-inline-true-mm");
      inlineInput.setAttribute("aria-label", "True distance in millimeters");
      inlineInput.addEventListener("pointerdown", (e) => e.stopPropagation());
      inlineInput.addEventListener("click", (e) => e.stopPropagation());
      const triggerSetDistance = (e) => {
        e?.stopPropagation?.();
        const raw = inlineInput.value.trim();
        const val = Number(raw);
        if (raw !== "" && Number.isFinite(val) && val > 0) {
          const factor = val / dist;
          if (factor >= 0.2 && factor <= 5.0 && typeof onApplyTrueDistance === "function") {
            onApplyTrueDistance(payload, val, setDistBtn);
            return;
          }
          onRequestScalePopover?.(payload, val);
          return;
        }
        onRequestScalePopover?.(payload);
      };
      inlineInput.addEventListener("keydown", (e) => {
        e.stopPropagation();
        if (e.key === "Enter") {
          e.preventDefault();
          triggerSetDistance(e);
        } else if (e.key === "Escape") {
          inlineInput.blur();
        }
      });

      const setDistBtn = document.createElement("button");
      setDistBtn.type = "button";
      setDistBtn.id = "btnOpenCaliperScalePopover";
      setDistBtn.className = "sm primary";
      setDistBtn.setAttribute("data-testid", "caliper-set-distance-btn");
      setDistBtn.textContent = "Set True Distance";
      setDistBtn.addEventListener("click", triggerSetDistance);

      children.push(inlineInput, setDistBtn);
    }
    const inlineClear = document.createElement("button");
    inlineClear.type = "button";
    inlineClear.id = "btnInlineClearMeasure";
    inlineClear.className = "sm ghost";
    inlineClear.setAttribute("data-testid", "caliper-clear-btn");
    inlineClear.setAttribute("aria-label", "Clear caliper measurement");
    inlineClear.textContent = "Clear";
    inlineClear.addEventListener("click", (e) => {
      e.stopPropagation();
      clearMeasurements();
    });
    children.push(inlineClear);
    readout.replaceChildren(...children);
    updateSnapHint("");
    onCaliperMeasured?.(dist, payload);
  }

  function setMeasureMode(on) {
    measureMode = Boolean(on);
    measureBtn?.classList.toggle("active", measureMode);
    if (!measureMode) {
      if (snapReticle) snapReticle.visible = false;
      updateSnapHint("");
    } else {
      updateSnapHint("Click Point A · Snaps to vertices/edges (hold Shift for free surface)");
    }
    onMeasureModeChange?.(measureMode);
  }

  function handlePointerMove(ev) {
    if (measureMode) {
      const snapped = computeSnappedHit(ev);
      updateSnapReticle(snapped);
      return;
    }
    if (heatmapMesh && typeof onHeatmapHover === "function") {
      const hit = pickAt(ev);
      onHeatmapHover(hit ? sampleHeatmapAtHit(hit) : null);
    }
  }

  function handlePointerDown(ev) {
    pointerDownPos = { x: ev.clientX, y: ev.clientY };
  }

  function handlePointerUp(ev) {
    if (!pointerDownPos) return;
    const moved = Math.hypot(ev.clientX - pointerDownPos.x, ev.clientY - pointerDownPos.y);
    pointerDownPos = null;
    if (moved > 5) return;
    if (measureMode) {
      if (ev.button === 0) addMeasurePoint(ev);
      return;
    }
    if (heatmapMesh && typeof onHeatmapPick === "function") {
      const hit = pickAt(ev);
      if (hit) {
        const sample = sampleHeatmapAtHit(hit);
        if (sample) onHeatmapPick(sample);
      }
    }
  }

  function init() {
    if (!THREE || renderer) return;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, stencil: true });
    } catch (err) {
      console.warn(`WebGL unavailable for #${containerId}:`, err);
      setUnavailable("WebGL unavailable");
      return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.toneMapping = THREE.NeutralToneMapping ?? THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.05;
    renderer.shadowMap.enabled = false; // no cast shadows: every side of the part stays readable
    container.prepend(renderer.domElement);

    scene = new THREE.Scene();
    camera = new THREE.PerspectiveCamera(42, 1, 0.5, 5000);
    camera.position.set(...DEFAULT_CAMERA_POSITION);
    controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.addEventListener?.("start", () => {
      pendingSyncedView = null;
      onUserOrbit?.();
    });

    grid = new THREE.GridHelper(200, 20, 0x22d3ee, 0x1e293b);
    grid.renderOrder = 10; // after showChanges() has drawn its layers
    measureGroup = new THREE.Group();
    measureGroup.renderOrder = 10;
    snapReticle = new THREE.Mesh(
      new THREE.RingGeometry(0.6, 1.0, 24),
      new THREE.MeshBasicMaterial({ color: 0x22d3ee, side: THREE.DoubleSide, depthTest: false })
    );
    snapReticle.visible = false;
    snapReticle.renderOrder = 12;

    // Lights ride with the camera, so whichever side you orbit to is lit like the front
    const hemi = new THREE.HemisphereLight(0xf8fafc, 0xdbeafe, 0.95); // bright ground: no black undersides
    const ambient = new THREE.AmbientLight(0xffffff, 0.35);

    const camKey = new THREE.DirectionalLight(0xffffff, 1.65);
    camKey.position.set(0.55, 0.65, 1.0);
    camKey.target.position.set(0, 0, 0);

    const camFill = new THREE.DirectionalLight(0xe0f2fe, 0.75);
    camFill.position.set(-0.75, -0.45, 0.85);
    camFill.target.position.set(0, 0, 0);

    const camRim = new THREE.DirectionalLight(0xf8fafc, 0.5);
    camRim.position.set(-0.35, 0.85, -0.6);
    camRim.target.position.set(0, 0, 0);

    camera.add(camKey, camKey.target, camFill, camFill.target, camRim, camRim.target);
    scene.add(camera, grid, measureGroup, hemi, ambient);
    scene.add(snapReticle);
    liveMeshLayer = createLiveMeshStreamLayer(THREE, { color: meshColor });
    frustumLayer = createCameraFrustumRingLayer(THREE);
    scene.add(liveMeshLayer.mesh, frustumLayer.mesh);
    if (enableRigOverlay) {
      rigLayer = createScanRigLayer(THREE, { onUpdate: render, platterOnly: Boolean(rigPlatterOnly) });
      scene.add(rigLayer.group);
    }
    if (enableViewCube && container) {
      viewCube = createViewCubeWidget({
        container,
        onSelectFace: (faceKey) => {
          orientToFace(faceKey, { straightOn: true });
        },
        onResetView: () => {
          frameHomeView();
        },
        testIdPrefix: `${containerId}-viewcube`,
      });
      viewCube.update(camera.quaternion);
    }

    raycaster = new THREE.Raycaster();
    readout?.addEventListener("pointerdown", (e) => e.stopPropagation());
    readout?.addEventListener("click", (e) => e.stopPropagation());
    renderer.domElement.addEventListener("pointerdown", handlePointerDown);
    renderer.domElement.addEventListener("pointermove", handlePointerMove);
    renderer.domElement.addEventListener("pointerup", handlePointerUp);
    renderer.domElement.addEventListener("pointerleave", () => {
      if (snapReticle) snapReticle.visible = false;
      if (heatmapMesh) onHeatmapHover?.(null);
    });

    // Also fires when a hidden tab (0×0) becomes visible
    resizeObserver = new ResizeObserver(resize);
    resizeObserver.observe(container);

    if (pendingLoad) {
      const { url, ...opts } = pendingLoad;
      pendingLoad = null;
      load(url, opts);
    }
  }

  /**
   * Show an STL. A model that is already shown or loading is left alone unless `force` is set.
   * `keepView` leaves the camera and the model's place alone, for an edited version of the same part.
   * `keepCamera` preserves orbit/zoom when switching between versions (and keeps origin too when `alignedPair`).
   * `keepAngle` preserves the exact normalized viewing direction while reframing distance for scale-mismatched meshes.
   * `preTransform` (column-major 16-element matrix) maps the loaded STL into the comparison frame before framing.
   */
  function load(
    rawUrl,
    {
      force = false,
      key = null,
      keepView = false,
      keepCamera = false,
      keepAngle = false,
      alignedPair = false,
      preTransform = null,
      crossFadeMs = 0,
    } = {}
  ) {
    const path = new URL(rawUrl, location.origin).pathname;
    const modelKey = key || path;
    setEmpty(false);
    if (!scene) {
      pendingLoad = { url: rawUrl, key, keepView, keepCamera, keepAngle, alignedPair, preTransform, crossFadeMs };
      return;
    }
    if (!force && loadedKey === modelKey) return;
    loadedKey = modelKey;
    const seq = ++loadSeq;
    cancelCrossFade();
    const t0 = typeof performance !== "undefined" && performance.now ? performance.now() : Date.now();
    setStatus("Loading 3D mesh…");
    fetchViewportMeshEntry(path, { force })
      .then(({ entry, source }) => {
        if (seq !== loadSeq) return;
        const { geom, origBounds } = buildGeometryFromCacheEntry(entry, THREE, STLLoader);
        const hasPreTf = Array.isArray(preTransform) && preTransform.length === 16;
        if (hasPreTf) {
          geom.applyMatrix4(new THREE.Matrix4().fromArray(preTransform));
        }
        geom.computeBoundingBox();
        const box = (!hasPreTf && Array.isArray(origBounds) && origBounds.length === 6)
          ? new THREE.Box3(
              new THREE.Vector3(origBounds[0], origBounds[1], origBounds[2]),
              new THREE.Vector3(origBounds[3], origBounds[4], origBounds[5])
            )
          : geom.boundingBox;
        const { min, max } = box;
        const liveVisible = Boolean(liveMeshLayer?.isVisible?.());
        const hadMesh = Boolean((activeMesh || heatmapMesh || liveVisible || stlToView) && shownBox);
        const prevSize = shownSize;
        const boxesOverlap = Boolean(shownBox?.intersectsBox(box));
        const keepOrigin = (keepView || (keepCamera && alignedPair)) && hadMesh && boxesOverlap;
        const preserveCamera = (keepView && hadMesh && boxesOverlap) || (keepCamera && keepOrigin);
        const reframeAngle = !preserveCamera && (keepAngle || keepCamera) && hadMesh && Array.isArray(prevSize);
        const fadeDur = Math.max(0, Number(crossFadeMs) || 0);
        const shouldCrossFade = fadeDur > 0 && !heatmapMesh && (Boolean(activeMesh) || liveVisible);

        let outgoingMesh = null;
        if (shouldCrossFade && activeMesh) {
          outgoingMesh = activeMesh;
          activeMesh = null;
          shownKey = null;
          detachChanges();
        } else {
          detachMesh();
        }
        if (!heatmapMesh) detachScanGhost(); // it was placed over the previous model
        shownBox = box.clone();
        clearMeasurements();
        const size = [max.x - min.x, max.y - min.y, max.z - min.z];
        shownSize = size;
        if (!keepOrigin) stlToView = getStlToViewMatrix(min.toArray(), max.toArray());
        geom.applyMatrix4(new THREE.Matrix4().fromArray(stlToView));
        computeViewportNormals(geom, THREE);

        const mat = new THREE.MeshStandardMaterial({ ...MESH_SURFACE, color: meshColor });
        if (shouldCrossFade) {
          mat.transparent = true;
          mat.opacity = 0;
        }
        activeMesh = new THREE.Mesh(geom, mat);
        if (heatmapMesh) activeMesh.visible = false;
        scene.add(activeMesh);

        const synced = pendingSyncedView
          ? computeCameraPoseFromSyncState(
              pendingSyncedView,
              stlToView || Array.from(MAT_WORLD_TO_VIEW),
              size
            )
          : null;
        if (synced) {
          pendingSyncedView = null;
          snapCameraPose(synced.position, synced.target);
        } else if (reframeAngle) {
          const nextView = getReframe(
            camera.position.toArray(),
            controls.target.toArray(),
            prevSize,
            size
          );
          camera.position.set(...nextView.position);
          controls.target.set(...nextView.target);
          controls.update();
        } else if (!preserveCamera) {
          const maxDim = Math.max(...size, 30);
          camera.position.set(maxDim * 1.45, maxDim * 1.15, maxDim * 1.45);
          controls.target.set(0, size[2] * 0.45, 0);
          controls.update();
        }

        if (shouldCrossFade) {
          fadeOutMesh = outgoingMesh;
          if (fadeOutMesh?.material) {
            fadeOutMesh.material.transparent = true;
            fadeOutMesh.material.needsUpdate = true;
          }
          const startLiveOpacity = liveVisible ? liveMeshLayer.mesh.material.opacity : 0;
          activeCrossFade = startCrossFadeTween({
            durationMs: fadeDur,
            isCancelled: () => seq !== loadSeq,
            onProgress: (t) => {
              if (activeMesh?.material) {
                activeMesh.material.opacity = t;
              }
              if (fadeOutMesh?.material) {
                fadeOutMesh.material.opacity = 1 - t;
              }
              if (liveVisible && liveMeshLayer?.mesh?.material) {
                liveMeshLayer.mesh.material.opacity = startLiveOpacity * (1 - t);
              }
              render();
            },
            onComplete: () => {
              activeCrossFade = null;
              if (fadeOutMesh) {
                removeFromScene(fadeOutMesh);
                fadeOutMesh = null;
              }
              if (liveVisible) liveMeshLayer.clear();
              if (activeMesh?.material) {
                activeMesh.material.transparent = false;
                activeMesh.material.opacity = 1;
                activeMesh.material.needsUpdate = true;
              }
              render();
            },
            onCancel: () => {
              if (fadeOutMesh) {
                removeFromScene(fadeOutMesh);
                fadeOutMesh = null;
              }
              if (liveVisible) liveMeshLayer.clear();
            },
          });
        } else if (liveVisible) {
          liveMeshLayer.clear();
        }

        shownKey = modelKey;
        const elapsedMs = Math.max(0, Math.round((typeof performance !== "undefined" && performance.now ? performance.now() : Date.now()) - t0));
        const tag = source === "cache" ? "cached" : source === "304" ? `${elapsedMs} ms · 304` : `${elapsedMs} ms`;
        setStatus(`Loaded ${path.split("/").pop()} (${tag})`);
        onMeshLoaded?.(modelKey, size);
        render();
      })
      .catch(() => {
        if (seq !== loadSeq) return;
        loadedKey = null;
        setStatus("Failed to load STL");
      });
  }

  function snapCameraPose(position, target) {
    if (!camera || !controls) return;
    const prevDamp = controls.enableDamping;
    controls.enableDamping = false;
    camera.position.set(...position);
    controls.target.set(...target);
    controls.update();
    controls.enableDamping = prevDamp;
  }

  function resetCamera() {
    snapCameraPose(DEFAULT_CAMERA_POSITION, DEFAULT_CAMERA_TARGET);
  }

  function frameHomeView() {
    if (!camera || !controls) return false;
    if (Array.isArray(shownSize) && shownSize.length >= 3) {
      const maxDim = Math.max(shownSize[0], shownSize[1], shownSize[2], 30);
      snapCameraPose([maxDim * 1.45, maxDim * 1.15, maxDim * 1.45], [0, shownSize[2] * 0.45, 0]);
      render();
      return true;
    }
    resetCamera();
    render();
    return true;
  }

  function orientToFace(faceKey, opts = {}) {
    if (!camera || !controls) return false;
    const pose = computeFaceCameraPose(faceKey, shownSize || [80, 80, 80], opts);
    snapCameraPose(pose.position, pose.target);
    render();
    return true;
  }

  function getViewSyncState() {
    if (!camera || !controls || !(activeMesh || heatmapMesh || liveMeshLayer?.isVisible?.() || (shownBox && stlToView))) {
      return null;
    }
    const m = stlToView || Array.from(MAT_WORLD_TO_VIEW);
    const camPos = camera.position.toArray();
    const tgtPos = controls.target.toArray();
    const pose = computeViewportViewVectorStl(camPos, tgtPos, m);
    if (!pose?.view_dir_stl) return null;

    // Extract true camera screen-up vector in STL space so straight Top/Bottom roll is preserved
    let upStl = null;
    if (typeof camera.updateMatrixWorld === "function" && camera.matrixWorld?.elements?.length === 16) {
      camera.updateMatrixWorld();
      const e = camera.matrixWorld.elements;
      const ux = e[4];
      const uy = e[5];
      const uz = e[6];
      const uLen = Math.hypot(ux, uy, uz);
      if (Number.isFinite(uLen) && uLen > 1e-6) {
        const uv = [ux / uLen, uy / uLen, uz / uLen];
        const sx = m[0] * uv[0] + m[1] * uv[1] + m[2] * uv[2];
        const sy = m[4] * uv[0] + m[5] * uv[1] + m[6] * uv[2];
        const sz = m[8] * uv[0] + m[9] * uv[1] + m[10] * uv[2];
        const sLen = Math.hypot(sx, sy, sz);
        if (Number.isFinite(sLen) && sLen > 1e-6) {
          upStl = [sx / sLen, sy / sLen, sz / sLen];
        }
      }
    }

    const dist = Math.hypot(camPos[0] - tgtPos[0], camPos[1] - tgtPos[1], camPos[2] - tgtPos[2]);
    const maxDim = Array.isArray(shownSize) ? Math.max(shownSize[0], shownSize[1], shownSize[2], 30) : 80;
    const relDist = Number.isFinite(dist) && maxDim > 0 ? dist / maxDim : 2.0;
    return {
      dirStl: pose.view_dir_stl,
      upStl,
      camPosStl: applyRigid4x4Point(m, camPos, true),
      targetStl: applyRigid4x4Point(m, tgtPos, true),
      relDist,
    };
  }

  function syncViewPoseState(syncedState) {
    if (!syncedState || !Array.isArray(syncedState.dirStl) || syncedState.dirStl.length < 3) return false;
    if (
      camera
      && controls
      && (activeMesh || heatmapMesh || liveMeshLayer?.isVisible?.() || (shownBox && stlToView))
      && Array.isArray(shownSize)
    ) {
      const nextPose = computeCameraPoseFromSyncState(
        syncedState,
        stlToView || Array.from(MAT_WORLD_TO_VIEW),
        shownSize
      );
      if (!nextPose) return false;
      pendingSyncedView = null;
      snapCameraPose(nextPose.position, nextPose.target);
      render();
      return true;
    }
    pendingSyncedView = {
      ...syncedState,
      dirStl: [...syncedState.dirStl],
      upStl: Array.isArray(syncedState.upStl) ? [...syncedState.upStl] : null,
      camPosStl: Array.isArray(syncedState.camPosStl) ? [...syncedState.camPosStl] : null,
      targetStl: Array.isArray(syncedState.targetStl) ? [...syncedState.targetStl] : null,
    };
    return true;
  }

  function syncViewDirectionStl(dirStl, relDist = 2.0) {
    if (!Array.isArray(dirStl) || dirStl.length < 3) return false;
    return syncViewPoseState({ dirStl, relDist, useRigidPoints: false });
  }

  /**
   * Empty the viewport for another project: no model, preview, heatmap, ghost, live mesh or camera poses stay behind.
   * Drawing comes last. A viewport on a hidden stage is not in the render loop, so an earlier frame would stay on it.
   */
  function clear() {
    loadSeq += 1; // answers that are still on their way are dropped
    cancelCrossFade();
    loadedKey = null;
    pendingLoad = null;
    pendingSyncedView = null;
    liveMeshLayer?.clear();
    frustumLayer?.clear();
    detachHeatmap();
    detachMesh();
    shownBox = null;
    shownSize = null;
    stlToView = null;
    clearMeasurements();
    setMeasureMode(false);
    resetCamera();
    setStatus(emptyStatus);
    setEmpty(true);
    render();
  }

  function startMeasuring() {
    if (!activeMesh && !heatmapMesh) {
      toastFn("No 3D model loaded", measureHint, "warn");
      return false;
    }
    setMeasureMode(true);
    onMeasureStart?.();
    readout.style.display = "flex";
    readout.textContent = "Caliper active — click Point A on your 3D part";
    return true;
  }

  measureBtn.addEventListener("click", () => {
    if (!activeMesh && !heatmapMesh) {
      toastFn("No 3D model loaded", measureHint, "warn");
      return;
    }
    if (measureMode) {
      setMeasureMode(false);
      clearMeasurements();
    } else {
      startMeasuring();
    }
  });
  clearBtn.addEventListener("click", clearMeasurements);

  function projectStlPoint(stlPt) {
    if (!THREE || !camera || !renderer || !Array.isArray(stlPt) || stlPt.length < 3) return null;
    const rect = renderer.domElement.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const v = new THREE.Vector3(Number(stlPt[0]) || 0, Number(stlPt[1]) || 0, Number(stlPt[2]) || 0);
    if (Array.isArray(stlToView) && stlToView.length === 16) {
      v.applyMatrix4(new THREE.Matrix4().fromArray(stlToView));
    }
    v.project(camera);
    const visible = v.z >= -1 && v.z <= 1;
    const x = (v.x * 0.5 + 0.5) * rect.width;
    const y = (-v.y * 0.5 + 0.5) * rect.height;
    return { x, y, z: v.z, visible, width: rect.width, height: rect.height };
  }

  function pickStlPoint(ev) {
    const hit = pickAt(ev);
    if (!hit) return null;
    if (heatmapMesh && heatmapData) {
      const sample = sampleHeatmapAtHit(hit);
      if (sample) {
        return {
          stlPoint: sample.stlPoint,
          viewPoint: [hit.point.x, hit.point.y, hit.point.z],
          face: sample.face,
          faceLabel: sample.faceLabel,
          signedMm: sample.signedMm,
        };
      }
    }
    const stlPoint = viewToStlPoint(hit.point);
    let stlNormal = [0, 0, 1];
    if (hit.face?.normal) {
      const nView = hit.face.normal.clone();
      stlNormal = [nView.x, -nView.z, nView.y];
      if (stlToView && THREE) {
        const m = new THREE.Matrix4().fromArray(stlToView).invert();
        const nm = new THREE.Matrix3().setFromMatrix4(m);
        const nStl = nView.clone().applyMatrix3(nm).normalize();
        stlNormal = [nStl.x, nStl.y, nStl.z];
      }
    }
    const { face, label } = classifyFaceFromNormal(stlNormal);
    return {
      stlPoint,
      viewPoint: [hit.point.x, hit.point.y, hit.point.z],
      face,
      faceLabel: label,
      signedMm: null,
    };
  }

  function addFrameListener(fn) {
    if (typeof fn === "function") frameListeners.add(fn);
    return () => frameListeners.delete(fn);
  }

  function removeFrameListener(fn) {
    frameListeners.delete(fn);
  }

  return {
    init,
    render,
    resize,
    load,
    clear,
    removeMesh,
    setUnavailable,
    pickAt,
    pickStlPoint,
    projectStlPoint,
    addFrameListener,
    removeFrameListener,
    showChanges,
    clearChanges,
    setHeatmapData,
    setHeatmapTolerance,
    setScanGhost,
    clearScanGhost,
    setScanGhostOpacity,
    setSectionPlane,
    clearHeatmap,
    orientToFace,
    frameHomeView,
    getViewSyncState,
    syncViewPoseState,
    syncViewDirectionStl,
    hasFramedModel: () => Boolean(activeMesh || heatmapMesh || liveMeshLayer?.isVisible?.() || (shownBox && stlToView)),
    updateLiveMesh,
    clearLiveMesh,
    addCameraFrustum,
    clearCameraFrustums,
    setRigPose,
    setRigVisible,
    isRigVisible: () => Boolean(rigLayer?.isVisible?.()),
    isRigCameraIndicatorVisible: () => Boolean(rigLayer?.isCameraIndicatorVisible?.()),
    hasRigUserOverride: () => rigUserOverride !== null,
    getViewPoseStl: () => {
      if (!camera || !controls) return null;
      return computeViewportViewVectorStl(
        camera.position.toArray(),
        controls.target.toArray(),
        stlToView || Array.from(MAT_WORLD_TO_VIEW)
      );
    },
    isHeatmapActive: () => Boolean(heatmapMesh),
    hasScanGhost: () => Boolean(scanGhostMesh),
    hasLiveMesh: () => Boolean(liveMeshLayer?.isVisible?.()),
    hasMesh: () => Boolean(activeMesh || heatmapMesh || liveMeshLayer?.isVisible?.()),
    canEdit: () => Boolean(renderer),
    shownKey: () => shownKey,
    isMeasuring: () => Boolean(measureMode),
    startMeasuring,
    stage: () => ({ scene, camera, controls, canvas: renderer.domElement, mesh: activeMesh, stlToView }),
    stopMeasuring: () => {
      setMeasureMode(false);
      clearMeasurements();
    },
    setGridVisible: (visible) => {
      if (grid) grid.visible = visible;
    },
  };
}
