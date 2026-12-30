// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Interactive SVG 3D ViewCube orientation gizmo + Home/Reset View button.
 *
 * Renders a shaded 3D cube (Front/Back/Left/Right/Top/Bottom) and STL XYZ axis triad
 * synced to the main Three.js camera quaternion with zero extra WebGL contexts or <canvas> nodes.
 * Security invariant: strictly uses createElement / createElementNS / textContent — zero innerHTML.
 */

const SVG_NS = "http://www.w3.org/2000/svg";
const HALF = 1.0;

/** Canonical cube faces in Three.js Y-up view space (matching stlToViewMatrix: +X=Right, +Y=Top/+Z_stl, +Z=Front/-Y_stl). */
export const VIEWCUBE_FACES = Object.freeze([
  { key: "front", label: "Front", normal: [0, 0, 1], right: [1, 0, 0], up: [0, 1, 0] },
  { key: "back", label: "Back", normal: [0, 0, -1], right: [-1, 0, 0], up: [0, 1, 0] },
  { key: "right", label: "Right", normal: [1, 0, 0], right: [0, 0, -1], up: [0, 1, 0] },
  { key: "left", label: "Left", normal: [-1, 0, 0], right: [0, 0, 1], up: [0, 1, 0] },
  { key: "top", label: "Top", normal: [0, 1, 0], right: [1, 0, 0], up: [0, 0, -1] },
  { key: "bottom", label: "Bottom", normal: [0, -1, 0], right: [1, 0, 0], up: [0, 0, 1] },
]);

/** STL XYZ axes in Three.js Y-up view space anchored at the bottom-left-front cube corner (-1, -1, +1). */
export const VIEWCUBE_AXES = Object.freeze([
  { key: "x", label: "X", faceKey: "right", dir: [1, 0, 0], color: "#d97c7c" },
  { key: "y", label: "Y", faceKey: "back", dir: [0, 0, -1], color: "#7ab87a" },
  { key: "z", label: "Z", faceKey: "top", dir: [0, 1, 0], color: "#818cf8" },
]);

/** Rotate 3D vector v by the inverse of unit quaternion q = [x, y, z, w]. */
export function rotateVecByInvQuat(v, q) {
  const vx = Number(v[0]) || 0;
  const vy = Number(v[1]) || 0;
  const vz = Number(v[2]) || 0;
  const qx = -(Number(q[0]) || 0);
  const qy = -(Number(q[1]) || 0);
  const qz = -(Number(q[2]) || 0);
  const qw = Number.isFinite(Number(q[3])) ? Number(q[3]) : 1;

  const tx = 2 * (qy * vz - qz * vy);
  const ty = 2 * (qz * vx - qx * vz);
  const tz = 2 * (qx * vy - qy * vx);

  return [
    vx + qw * tx + (qy * tz - qz * ty),
    vy + qw * ty + (qz * tx - qx * tz),
    vz + qw * tz + (qx * ty - qy * tx),
  ];
}

/**
 * Project all front-facing ViewCube faces into 2D SVG coordinates, sorted back-to-front.
 */
export function projectViewCubeFaces(camQuat, { centerX = 42, centerY = 42, scale = 18 } = {}) {
  const q = Array.isArray(camQuat)
    ? camQuat
    : [camQuat?.x ?? 0, camQuat?.y ?? 0, camQuat?.z ?? 0, camQuat?.w ?? 1];

  const projected = [];
  for (const face of VIEWCUBE_FACES) {
    const n = rotateVecByInvQuat(face.normal, q);
    if (n[2] <= 0.02) continue;
    const u = rotateVecByInvQuat(face.right, q);
    const v = rotateVecByInvQuat(face.up, q);

    const cx = centerX + n[0] * HALF * scale;
    const cy = centerY - n[1] * HALF * scale;
    const ux = u[0] * HALF * scale;
    const uy = -u[1] * HALF * scale;
    const vx = v[0] * HALF * scale;
    const vy = -v[1] * HALF * scale;

    const corners = [
      [cx - ux + vx, cy - uy + vy],
      [cx + ux + vx, cy + uy + vy],
      [cx + ux - vx, cy + uy - vy],
      [cx - ux - vx, cy - uy - vy],
    ];
    projected.push({
      key: face.key,
      label: face.label,
      normal: n,
      center: [cx, cy],
      uVec: [ux, uy],
      vVec: [vx, vy],
      corners,
      depth: n[2],
    });
  }
  projected.sort((a, b) => a.depth - b.depth);
  return projected;
}

function pointInConvexQuad(px, py, pts) {
  let pos = 0;
  let neg = 0;
  for (let i = 0; i < pts.length; i += 1) {
    const [x1, y1] = pts[i];
    const [x2, y2] = pts[(i + 1) % pts.length];
    const cross = (x2 - x1) * (py - y1) - (y2 - y1) * (px - x1);
    if (cross > 0) pos += 1;
    else if (cross < 0) neg += 1;
    if (pos > 0 && neg > 0) return false;
  }
  return true;
}

/** Return the frontmost ViewCube face key under (px, py), or null. */
export function hitTestViewCubeFace(px, py, projectedFaces) {
  if (!Array.isArray(projectedFaces)) return null;
  for (let i = projectedFaces.length - 1; i >= 0; i -= 1) {
    if (pointInConvexQuad(px, py, projectedFaces[i].corners)) {
      return projectedFaces[i].key;
    }
  }
  return null;
}

function buildHomeIconSvg(doc) {
  const svg = doc.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", "16");
  svg.setAttribute("height", "16");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.75");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");

  const paths = [
    "M4 8V6a2 2 0 0 1 2-2h2",
    "M16 4h2a2 2 0 0 1 2 2v2",
    "M20 16v2a2 2 0 0 1-2 2h-2",
    "M8 20H6a2 2 0 0 1-2-2v-2",
    "M12 7.5 16 9.8v4.4L12 16.5 8 14.2V9.8L12 7.5Z",
    "M12 12v4.5",
    "M12 12 16 9.8",
    "M12 12 8 9.8",
  ];
  for (const d of paths) {
    const p = doc.createElementNS(SVG_NS, "path");
    p.setAttribute("d", d);
    svg.appendChild(p);
  }
  return svg;
}

function svgEl(doc, tag, attrs = {}) {
  const node = doc.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    node.setAttribute(k, String(v));
  }
  return node;
}

/**
 * Mount an interactive SVG ViewCube gizmo + Home/Reset View button inside a 3D viewport container.
 */
export function createViewCubeWidget({
  container,
  doc = typeof document !== "undefined" ? document : null,
  onSelectFace = () => {},
  onResetView = () => {},
  testIdPrefix = "viewcube",
} = {}) {
  if (!container || !doc || typeof doc.createElement !== "function" || typeof doc.createElementNS !== "function") {
    return { update: () => {}, dispose: () => {}, element: null };
  }

  const SIZE_W = 84;
  const SIZE_H = 84;
  const CENTER_X = 40;
  const CENTER_Y = 44;
  const SCALE = 18;
  const AXIS_LEN = 2.45;
  const AXIS_ORIGIN = [-HALF, -HALF, HALF];

  const wrap = doc.createElement("div");
  wrap.className = "viewport-viewcube";
  wrap.setAttribute("data-testid", `${testIdPrefix}-widget`);

  const svg = svgEl(doc, "svg", {
    class: "viewport-viewcube-svg",
    viewBox: `0 0 ${SIZE_W} ${SIZE_H}`,
    width: SIZE_W,
    height: SIZE_H,
    role: "group",
    "aria-label": "3D view orientation cube",
    "data-testid": `${testIdPrefix}-svg`,
  });

  const backAxesGroup = svgEl(doc, "g", { class: "viewcube-axes-back" });
  const facesGroup = svgEl(doc, "g", { class: "viewcube-faces" });
  const frontAxesGroup = svgEl(doc, "g", { class: "viewcube-axes-front" });
  svg.append(backAxesGroup, facesGroup, frontAxesGroup);

  const homeBtn = doc.createElement("button");
  homeBtn.type = "button";
  homeBtn.className = "viewport-viewcube-home";
  homeBtn.setAttribute("data-testid", `${testIdPrefix}-home-btn`);
  homeBtn.setAttribute("aria-label", "Reset 3D view");
  homeBtn.title = "Reset 3D view";
  homeBtn.appendChild(buildHomeIconSvg(doc));

  wrap.append(svg, homeBtn);
  container.appendChild(wrap);

  let lastQuat = [0, 0, 0, 1];
  let lastPaintedQuat = null;
  let lastFacesOrderSig = "";
  let lastBackAxesSig = "";
  let lastFrontAxesSig = "";
  let hoveredFace = null;

  // Pre-build reusable face groups & axis groups so update() never allocates DOM nodes per frame
  const faceNodes = new Map();
  for (const face of VIEWCUBE_FACES) {
    const g = svgEl(doc, "g", {
      class: "viewcube-face",
      "data-face": face.key,
      "data-testid": `${testIdPrefix}-face-${face.key}`,
    });
    const title = doc.createElementNS(SVG_NS, "title");
    title.textContent = `${face.label} view`;
    const poly = svgEl(doc, "polygon", { class: "viewcube-face-poly" });
    const label = svgEl(doc, "text", {
      class: "viewcube-face-label",
      "text-anchor": "middle",
      "dominant-baseline": "central",
    });
    label.textContent = face.label;
    g.append(title, poly, label);

    g.addEventListener("pointerenter", () => {
      hoveredFace = face.key;
      paint({ force: true });
    });
    g.addEventListener("pointerleave", () => {
      if (hoveredFace === face.key) {
        hoveredFace = null;
        paint({ force: true });
      }
    });
    g.addEventListener("pointerdown", (ev) => ev.stopPropagation());
    g.addEventListener("click", (ev) => {
      ev.stopPropagation();
      onSelectFace(face.key);
    });
    faceNodes.set(face.key, { g, poly, label });
  }

  const axisNodes = new Map();
  for (const ax of VIEWCUBE_AXES) {
    const g = svgEl(doc, "g", {
      class: "viewcube-axis",
      "data-axis": ax.key,
      "data-testid": `${testIdPrefix}-axis-${ax.key}`,
    });
    const title = doc.createElementNS(SVG_NS, "title");
    title.textContent = `${ax.label} axis (${ax.faceKey} view)`;
    const hitDot = svgEl(doc, "circle", {
      r: "8",
      fill: "transparent",
    });
    const line = svgEl(doc, "line", { stroke: ax.color, "stroke-width": "1.6", "stroke-linecap": "round", "pointer-events": "none" });
    const head = svgEl(doc, "polygon", { fill: ax.color });
    const text = svgEl(doc, "text", {
      fill: ax.color,
      "font-size": "9.5",
      "font-weight": "600",
      "text-anchor": "middle",
      "dominant-baseline": "central",
    });
    text.textContent = ax.label;
    g.append(title, hitDot, line, head, text);
    g.addEventListener("pointerdown", (ev) => ev.stopPropagation());
    g.addEventListener("click", (ev) => {
      ev.stopPropagation();
      onSelectFace(ax.faceKey);
    });
    axisNodes.set(ax.key, { g, hitDot, line, head, text });
  }

  function clearChildren(node) {
    if (typeof node.replaceChildren === "function") {
      node.replaceChildren();
    } else if (typeof node.removeChild === "function") {
      while (node.firstChild) node.removeChild(node.firstChild);
    }
  }

  function updateAxisNode(ax, ox, oy, x1, y1) {
    const nodes = axisNodes.get(ax.key);
    const dx = x1 - ox;
    const dy = y1 - oy;
    const len = Math.hypot(dx, dy);
    if (len < 3) {
      nodes.g.setAttribute("visibility", "hidden");
      return nodes.g;
    }
    nodes.g.setAttribute("visibility", "visible");
    const ux = dx / len;
    const uy = dy / len;
    const headLen = Math.min(6, len * 0.35);
    const headW = 2.8;

    nodes.hitDot.setAttribute("cx", (x1 + ux * 4.5).toFixed(1));
    nodes.hitDot.setAttribute("cy", (y1 + uy * 4.5).toFixed(1));
    nodes.line.setAttribute("x1", ox.toFixed(1));
    nodes.line.setAttribute("y1", oy.toFixed(1));
    nodes.line.setAttribute("x2", (x1 - ux * headLen * 0.65).toFixed(1));
    nodes.line.setAttribute("y2", (y1 - uy * headLen * 0.65).toFixed(1));

    const p1 = `${x1.toFixed(1)},${y1.toFixed(1)}`;
    const p2 = `${(x1 - ux * headLen - uy * headW).toFixed(1)},${(y1 - uy * headLen + ux * headW).toFixed(1)}`;
    const p3 = `${(x1 - ux * headLen + uy * headW).toFixed(1)},${(y1 - uy * headLen - ux * headW).toFixed(1)}`;
    nodes.head.setAttribute("points", `${p1} ${p2} ${p3}`);

    nodes.text.setAttribute("x", (x1 + ux * 7.2).toFixed(1));
    nodes.text.setAttribute("y", (y1 + uy * 7.2).toFixed(1));
    return nodes.g;
  }

  function paint({ force = false } = {}) {
    if (
      !force
      && lastPaintedQuat
      && Math.abs(lastQuat[0] - lastPaintedQuat[0]) < 1e-5
      && Math.abs(lastQuat[1] - lastPaintedQuat[1]) < 1e-5
      && Math.abs(lastQuat[2] - lastPaintedQuat[2]) < 1e-5
      && Math.abs(lastQuat[3] - lastPaintedQuat[3]) < 1e-5
    ) {
      return;
    }
    lastPaintedQuat = [...lastQuat];

    const originRot = rotateVecByInvQuat(AXIS_ORIGIN, lastQuat);
    const ox = CENTER_X + originRot[0] * SCALE;
    const oy = CENTER_Y - originRot[1] * SCALE;

    const axesProj = VIEWCUBE_AXES.map((ax) => {
      const tipWorld = [
        AXIS_ORIGIN[0] + ax.dir[0] * AXIS_LEN,
        AXIS_ORIGIN[1] + ax.dir[1] * AXIS_LEN,
        AXIS_ORIGIN[2] + ax.dir[2] * AXIS_LEN,
      ];
      const tipRot = rotateVecByInvQuat(tipWorld, lastQuat);
      return {
        ...ax,
        x1: CENTER_X + tipRot[0] * SCALE,
        y1: CENTER_Y - tipRot[1] * SCALE,
        depth: (originRot[2] + tipRot[2]) * 0.5,
      };
    });
    axesProj.sort((a, b) => a.depth - b.depth);

    const backAxes = [];
    const frontAxes = [];
    for (const ax of axesProj) {
      updateAxisNode(ax, ox, oy, ax.x1, ax.y1);
      if (ax.depth < 0) backAxes.push(ax.key);
      else frontAxes.push(ax.key);
    }
    const backSig = backAxes.join(",");
    if (backSig !== lastBackAxesSig) {
      clearChildren(backAxesGroup);
      for (const k of backAxes) backAxesGroup.appendChild(axisNodes.get(k).g);
      lastBackAxesSig = backSig;
    }

    const projectedFaces = projectViewCubeFaces(lastQuat, { centerX: CENTER_X, centerY: CENTER_Y, scale: SCALE });
    const facesSig = projectedFaces.map((f) => f.key).join(",");
    if (facesSig !== lastFacesOrderSig) {
      clearChildren(facesGroup);
      for (const face of projectedFaces) facesGroup.appendChild(faceNodes.get(face.key).g);
      lastFacesOrderSig = facesSig;
    }

    for (const face of projectedFaces) {
      const nodes = faceNodes.get(face.key);
      const isHover = face.key === hoveredFace;
      const shade = Math.round(52 + Math.max(0, face.normal[2]) * 18 + face.normal[1] * 10);
      const fillRgb = isHover
        ? `rgb(${Math.min(255, shade + 24)}, ${Math.min(255, shade + 28)}, ${Math.min(255, shade + 36)})`
        : `rgb(${shade}, ${shade + 1}, ${shade + 5})`;

      nodes.poly.setAttribute(
        "points",
        face.corners.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ")
      );
      nodes.poly.setAttribute("fill", fillRgb);
      nodes.poly.setAttribute("stroke", isHover ? "rgba(34, 211, 238, 0.85)" : "rgba(148, 163, 184, 0.28)");
      nodes.poly.setAttribute("stroke-width", isHover ? "1.2" : "0.85");

      if (face.depth > 0.14) {
        const [ux, uy] = face.uVec;
        const [vx, vy] = face.vVec;
        const [cx, cy] = face.center;
        const s = 1 / 22;
        nodes.label.setAttribute("visibility", "visible");
        nodes.label.setAttribute("fill", isHover ? "#f8fafc" : "rgba(226, 232, 240, 0.92)");
        nodes.label.setAttribute(
          "transform",
          `matrix(${(ux * s).toFixed(4)} ${(uy * s).toFixed(4)} ${(-vx * s).toFixed(4)} ${(-vy * s).toFixed(4)} ${cx.toFixed(2)} ${cy.toFixed(2)})`
        );
      } else {
        nodes.label.setAttribute("visibility", "hidden");
      }
    }

    const frontSig = frontAxes.join(",");
    if (frontSig !== lastFrontAxesSig) {
      clearChildren(frontAxesGroup);
      for (const k of frontAxes) frontAxesGroup.appendChild(axisNodes.get(k).g);
      lastFrontAxesSig = frontSig;
    }
  }

  function update(camQuat) {
    if (!camQuat) return;
    lastQuat = Array.isArray(camQuat)
      ? [camQuat[0] ?? 0, camQuat[1] ?? 0, camQuat[2] ?? 0, camQuat[3] ?? 1]
      : [camQuat.x ?? 0, camQuat.y ?? 0, camQuat.z ?? 0, camQuat.w ?? 1];
    paint();
  }

  function onHomeClick(ev) {
    ev.stopPropagation();
    onResetView();
  }

  homeBtn.addEventListener("pointerdown", (ev) => ev.stopPropagation());
  homeBtn.addEventListener("click", onHomeClick);

  paint();

  function dispose() {
    homeBtn.removeEventListener("click", onHomeClick);
    wrap.remove();
  }

  return {
    element: wrap,
    svg,
    homeBtn,
    update,
    dispose,
    getHoveredFace: () => hoveredFace,
  };
}
