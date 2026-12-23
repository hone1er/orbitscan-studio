// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Three.js 3D STL viewport, shadow-free 360° camera-mounted lighting, stlToView framing,
 * Sim(3) taillight CAD-vs-raw-scan angle sync, and 2-click caliper Measure (mm).
 */

import { cacheBustUrl, showToast } from "./dom.js";

let THREE = null;
let OrbitControls = null;
let STLLoader = null;

/** Load offline vendored three.js modules via the page's <script type="importmap">. */
export async function loadThreeModules() {
  if (THREE && OrbitControls && STLLoader) {
    return { THREE, OrbitControls, STLLoader };
  }
  THREE = await import("three");
  ({ OrbitControls } = await import("three/addons/controls/OrbitControls.js"));
  ({ STLLoader } = await import("three/addons/loaders/STLLoader.js"));
  return { THREE, OrbitControls, STLLoader };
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

/** One orbitable STL viewport. Each instance owns its scene, mesh, caliper points and GPU resources. */
export function createOrbit3DViewport({
  containerId,
  statusId,
  readoutId,
  measureBtnId,
  clearBtnId,
  emptyOverlayId = null,
  meshColor,
  emptyStatus,
  measureHint,
  onCaliperMeasured = null,
  onMeasureStart = null,
  onMeshLoaded = null,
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
  let raycaster = null;
  let resizeObserver = null;
  let activeMesh = null;
  let measureMode = false;
  let measurePts = [];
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

  const setStatus = (text) => {
    statusEl.textContent = unavailable || text;
  };
  const setEmpty = (empty) => {
    if (emptyOverlay) emptyOverlay.style.display = empty ? "flex" : "none";
  };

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

  /** Where a pointer touches the model on screen: the Three.js hit, or null. */
  function pickAt(ev) {
    if (!activeMesh) return null;
    const rect = renderer.domElement.getBoundingClientRect();
    raycaster.setFromCamera(
      new THREE.Vector2(
        ((ev.clientX - rect.left) / rect.width) * 2 - 1,
        -((ev.clientY - rect.top) / rect.height) * 2 + 1
      ),
      camera
    );
    return raycaster.intersectObject(changes?.result || activeMesh, false)[0] || null;
  }

  function clearChanges() {
    changesSeq += 1;
    if (!changes) return;
    changes.group.removeFromParent();
    changes.group.children.forEach((mesh) => mesh.material.dispose());
    changes.result.geometry.dispose();
    changes = null;
    activeMesh.visible = true;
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

  function clearMeasurements() {
    measurePts = [];
    while (measureGroup?.children.length) removeFromScene(measureGroup.children[0]);
    readout.style.display = "none";
    clearBtn.style.display = "none";
    onCaliperMeasured?.(null);
  }

  function addMeasurePoint(ev) {
    if (!measureMode) return;
    const hit = pickAt(ev);
    if (!hit) return;
    const pt = hit.point.clone();
    if (measurePts.length >= 2) clearMeasurements();
    measurePts.push(pt);
    const dot = new THREE.Mesh(
      new THREE.SphereGeometry(Math.max(0.8, camera.position.length() * 0.006), 16, 16),
      new THREE.MeshBasicMaterial({ color: 0x22d3ee })
    );
    dot.position.copy(pt);
    measureGroup.add(dot);

    readout.style.display = "block";
    clearBtn.style.display = "inline-block";
    if (measurePts.length === 1) {
      readout.textContent = "Point 1 locked — click Point 2 on the part to measure (mm)";
      return;
    }
    const [p1, p2] = measurePts;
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
    const strong = document.createElement("b");
    strong.textContent = `Distance: ${dist.toFixed(2)} mm`;
    readout.replaceChildren(
      strong,
      document.createTextNode(`  (ΔX ${dx.toFixed(1)} · ΔY ${dy.toFixed(1)} · ΔZ ${dz.toFixed(1)} mm)`)
    );
    onCaliperMeasured?.(dist);
  }

  function setMeasureMode(on) {
    measureMode = on;
    measureBtn.classList.toggle("active", on);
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

    raycaster = new THREE.Raycaster();
    renderer.domElement.addEventListener("pointerdown", addMeasurePoint);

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
    setStatus("Loading STL…");
    new STLLoader().load(
      cacheBustUrl(path),
      (geom) => {
        if (seq !== loadSeq) {
          geom.dispose();
          return;
        }
        if (Array.isArray(preTransform) && preTransform.length === 16) {
          geom.applyMatrix4(new THREE.Matrix4().fromArray(preTransform));
        }
        geom.computeBoundingBox();
        const { min, max } = geom.boundingBox;
        const hadMesh = Boolean(activeMesh && shownBox);
        const prevSize = shownSize;
        const boxesOverlap = Boolean(shownBox?.intersectsBox(geom.boundingBox));
        const keepOrigin = (keepView || (keepCamera && alignedPair)) && hadMesh && boxesOverlap;
        const preserveCamera = (keepView && hadMesh && boxesOverlap) || (keepCamera && keepOrigin);
        const reframeAngle = !preserveCamera && (keepAngle || keepCamera) && hadMesh && Array.isArray(prevSize);
        shownBox = geom.boundingBox.clone();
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
        setStatus(`Loaded ${path.split("/").pop()}`);
        onMeshLoaded?.(modelKey, size);
      },
      undefined,
      () => {
        if (seq !== loadSeq) return;
        loadedKey = null;
        setStatus("Failed to load STL");
      }
    );
  }

  function clear() {
    loadSeq += 1;
    loadedKey = null;
    pendingLoad = null;
    shownBox = null;
    shownSize = null;
    stlToView = null;
    removeMesh();
    clearMeasurements();
    setMeasureMode(false);
    setStatus(emptyStatus);
    setEmpty(true);
  }

  measureBtn.addEventListener("click", () => {
    if (!activeMesh) {
      toastFn("No 3D model loaded", measureHint, "warn");
      return;
    }
    setMeasureMode(!measureMode);
    if (measureMode) {
      onMeasureStart?.();
      readout.style.display = "block";
      readout.textContent = "Caliper active — click Point 1 on your 3D part";
    } else {
      clearMeasurements();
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
    hasMesh: () => Boolean(activeMesh),
    canEdit: () => Boolean(renderer),
    shownKey: () => shownKey,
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
