// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Three.js 3D STL viewport, shadow-free 360° camera-mounted lighting, stlToView framing,
 * Sim(3) taillight CAD-vs-raw-scan angle sync, 2-point caliper Measure & Snap Scale,
 * and binary Float32 3D signed deviation heatmap overlay with section clipping.
 */

import { cacheBustUrl, showToast } from "./dom.js";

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
 * Pure alignment decision for CAD vs Raw Scan switching:
 * - Prefers `view_alignment` (`same_scale: true` -> rigid + alignedPair + keepCamera;
 *   `same_scale: false` -> pure SO(3) rotation + keepAngle).
 * - Ignores crooked legacy `grade === "FAIL"` `cad_to_scan_transform`.
 */
export function computeCadModelAlignment(deviationObj, cachedVa, matrixOps) {
  const { parseRigid4x4, invertRigid4x4, rowMajorToColMajor } = matrixOps;
  const dev = deviationObj && typeof deviationObj === "object" ? deviationObj : null;
  const viewAlignment =
    dev?.view_alignment && typeof dev.view_alignment === "object" ? dev.view_alignment : cachedVa || null;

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
  const parsedLegacy = gradeUpper !== "FAIL" ? parseRigid4x4(dev?.cad_to_scan_transform) : null;
  if (parsedLegacy) {
    return {
      scanToCadColMajor: rowMajorToColMajor(invertRigid4x4(parsedLegacy)),
      alignedPair: true,
      keepCamera: true,
      keepAngle: false,
      needsViewAlignmentFetch: !viewAlignment,
    };
  }
  return {
    scanToCadColMajor: null,
    alignedPair: false,
    keepCamera: false,
    keepAngle: true,
    needsViewAlignmentFetch: !viewAlignment,
  };
}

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
  onMeasureStart = null,
  onMeshLoaded = null,
  onHeatmapHover = null,
  onHeatmapPick = null,
  onFrame = null,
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

  function removeMesh() {
    clearChanges();
    if (activeMesh) removeFromScene(activeMesh);
    activeMesh = null;
    shownKey = null;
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

  function clearChanges() {
    changesSeq += 1;
    if (!changes) return;
    changes.group.removeFromParent();
    changes.group.children.forEach((mesh) => mesh.material.dispose());
    changes.result.geometry.dispose();
    changes = null;
    if (activeMesh && !heatmapMesh) activeMesh.visible = true;
  }

  /**
   * Show an edited STL over the model it was made from: what was taken away in red, what was added in green.
   */
  async function showChanges(url) {
    clearChanges();
    const seq = changesSeq;
    const geom = await new STLLoader().loadAsync(cacheBustUrl(url));
    if (seq !== changesSeq || !activeMesh) {
      geom.dispose();
      return false;
    }
    geom.applyMatrix4(new THREE.Matrix4().fromArray(stlToView)); // the same place as the model, not centered again
    geom.computeVertexNormals();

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

  function clearScanGhost() {
    scanGhostSeq += 1;
    if (scanGhostMesh) {
      removeFromScene(scanGhostMesh);
      scanGhostMesh = null;
    }
  }

  function clearHeatmap() {
    clearScanGhost();
    if (heatmapMesh) {
      removeFromScene(heatmapMesh);
      heatmapMesh = null;
    }
    heatmapData = null;
    sectionAxis = "off";
    activeClipPlanes = [];
    if (renderer) renderer.localClippingEnabled = false;
    if (activeMesh && !changes) activeMesh.visible = true;
    onHeatmapHover?.(null);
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
      const maxDim = Math.max(...shownSize, 30);
      camera.position.set(maxDim * 1.45, maxDim * 1.15, maxDim * 1.45);
      controls.target.set(0, shownSize[2] * 0.45, 0);
      controls.update();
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
    clearScanGhost();
    if (!rawUrl || !scene || !THREE || !STLLoader) return false;
    const seq = ++scanGhostSeq;
    const path = new URL(rawUrl, location.origin).pathname;
    try {
      const { entry } = await fetchViewportMeshEntry(path, { force: false });
      if (seq !== scanGhostSeq || !heatmapMesh) {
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
    if (typeof onRequestScalePopover === "function") {
      const setDistBtn = document.createElement("button");
      setDistBtn.type = "button";
      setDistBtn.id = "btnOpenCaliperScalePopover";
      setDistBtn.className = "sm primary";
      setDistBtn.setAttribute("data-testid", "caliper-set-distance-btn");
      setDistBtn.textContent = "Set True Distance (mm)";
      setDistBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        onRequestScalePopover(payload);
      });
      children.push(setDistBtn);
    }
    const inlineClear = document.createElement("button");
    inlineClear.type = "button";
    inlineClear.className = "sm ghost";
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
    measureMode = on;
    measureBtn.classList.toggle("active", on);
    if (!on) {
      if (snapReticle) snapReticle.visible = false;
      updateSnapHint("");
    } else {
      updateSnapHint("Click Point A · Snaps to vertices/edges (hold Shift for free surface)");
    }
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
    if (measureMode) {
      addMeasurePoint(ev);
    }
  }

  function handlePointerUp(ev) {
    if (!pointerDownPos) return;
    const moved = Math.hypot(ev.clientX - pointerDownPos.x, ev.clientY - pointerDownPos.y);
    pointerDownPos = null;
    if (moved > 5 || measureMode) return;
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
    camera.position.set(140, 120, 140);
    controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;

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

    raycaster = new THREE.Raycaster();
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
    { force = false, key = null, keepView = false, keepCamera = false, keepAngle = false, alignedPair = false, preTransform = null } = {}
  ) {
    const path = new URL(rawUrl, location.origin).pathname;
    const modelKey = key || path;
    setEmpty(false);
    if (!scene) {
      pendingLoad = { url: rawUrl, key, keepView, keepCamera, keepAngle, alignedPair, preTransform };
      return;
    }
    if (!force && loadedKey === modelKey) return;
    loadedKey = modelKey;
    const seq = ++loadSeq;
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
        const hadMesh = Boolean(activeMesh && shownBox);
        const prevSize = shownSize;
        const boxesOverlap = Boolean(shownBox?.intersectsBox(box));
        const keepOrigin = (keepView || (keepCamera && alignedPair)) && hadMesh && boxesOverlap;
        const preserveCamera = (keepView && hadMesh && boxesOverlap) || (keepCamera && keepOrigin);
        const reframeAngle = !preserveCamera && (keepAngle || keepCamera) && hadMesh && Array.isArray(prevSize);
        shownBox = box.clone();
        removeMesh();
        clearMeasurements();
        const size = [max.x - min.x, max.y - min.y, max.z - min.z];
        shownSize = size;
        if (!keepOrigin) stlToView = getStlToViewMatrix(min.toArray(), max.toArray());
        geom.applyMatrix4(new THREE.Matrix4().fromArray(stlToView));
        geom.computeVertexNormals();

        activeMesh = new THREE.Mesh(
          geom,
          new THREE.MeshStandardMaterial({ ...MESH_SURFACE, color: meshColor })
        );
        if (heatmapMesh) activeMesh.visible = false;
        scene.add(activeMesh);

        if (reframeAngle) {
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
        shownKey = modelKey;
        const elapsedMs = Math.max(0, Math.round((typeof performance !== "undefined" && performance.now ? performance.now() : Date.now()) - t0));
        const tag = source === "cache" ? "cached" : source === "304" ? `${elapsedMs} ms · 304` : `${elapsedMs} ms`;
        setStatus(`Loaded ${path.split("/").pop()} (${tag})`);
        onMeshLoaded?.(modelKey, size);
      })
      .catch(() => {
        if (seq !== loadSeq) return;
        loadedKey = null;
        setStatus("Failed to load STL");
      });
  }

  function clear() {
    loadSeq += 1;
    loadedKey = null;
    pendingLoad = null;
    shownBox = null;
    shownSize = null;
    stlToView = null;
    clearHeatmap();
    removeMesh();
    clearMeasurements();
    setMeasureMode(false);
    setStatus(emptyStatus);
    setEmpty(true);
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

  return {
    init,
    render,
    resize,
    load,
    clear,
    setUnavailable,
    pickAt,
    showChanges,
    clearChanges,
    setHeatmapData,
    setHeatmapTolerance,
    setScanGhost,
    setScanGhostOpacity,
    setSectionPlane,
    clearHeatmap,
    isHeatmapActive: () => Boolean(heatmapMesh),
    hasMesh: () => Boolean(activeMesh || heatmapMesh),
    canEdit: () => Boolean(renderer),
    shownKey: () => shownKey,
    isMeasuring: () => measureMode,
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
