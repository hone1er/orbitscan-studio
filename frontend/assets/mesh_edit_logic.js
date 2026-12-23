// SPDX-License-Identifier: AGPL-3.0-or-later
// OrbitScan Studio — Coordinates and hand-drawn loops for editing a scan (browser + Node testable).
// See docs/MESH_EDIT.md. Matrices are 4×4 column-major arrays, like THREE.Matrix4.elements.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.OrbitScanMeshEdit = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const MAX_LOOP_POINTS = 256;
  const MIN_LOOP_AREA_PX = 80;

  // ---------------------------------------------------------------------
  // Coordinates. STL: millimeters, Z up. View: Y up, centered, standing on the grid.
  // ---------------------------------------------------------------------

  /** The one transform between the STL file and the 3D view, from the STL's bounding box. */
  function stlToViewMatrix(min, max) {
    // (x, y, z) becomes (x - center x, z - lowest z, center y - y)
    return [
      1, 0, 0, 0,
      0, 0, -1, 0,
      0, 1, 0, 0,
      -(min[0] + max[0]) / 2, -min[2], (min[1] + max[1]) / 2, 1,
    ];
  }

  function multiply(a, b) {
    const out = [];
    for (let col = 0; col < 4; col++) {
      for (let row = 0; row < 4; row++) {
        let sum = 0;
        for (let k = 0; k < 4; k++) sum += a[k * 4 + row] * b[col * 4 + k];
        out.push(sum);
      }
    }
    return out;
  }

  /** `view_proj` of the spec: STL millimeters to clip space. */
  function stlToClipMatrix(projection, worldToCamera, stlToView) {
    return multiply(projection, multiply(worldToCamera, stlToView));
  }

  /** A direction in the view, as a unit vector in the STL file. */
  function viewToStlDirection(stlToView, d) {
    // stlToView only turns and moves, so its transpose turns back
    const m = stlToView;
    const v = [0, 4, 8].map((c) => m[c] * d[0] + m[c + 1] * d[1] + m[c + 2] * d[2]);
    const len = Math.hypot(v[0], v[1], v[2]) || 1;
    return v.map((c) => c / len);
  }

  /** A point in the view, in STL millimeters. */
  function viewToStlPoint(stlToView, p) {
    const m = stlToView;
    const d = [p[0] - m[12], p[1] - m[13], p[2] - m[14]];
    return [0, 4, 8].map((c) => m[c] * d[0] + m[c + 1] * d[1] + m[c + 2] * d[2]);
  }

  /**
   * Which way the surface faces around a tapped point. One scan triangle is too noisy to aim a hole with,
   * so this averages the triangles within `radius` that face the same way, weighted by area.
   * `positions` holds 9 numbers per triangle.
   */
  function averageNormal(positions, point, hitNormal, radius) {
    let normal = hitNormal;
    for (const minDot of [0.2, 0.6]) {
      const sum = [0, 0, 0];
      for (let i = 0; i + 8 < positions.length; i += 9) {
        const dx = (positions[i] + positions[i + 3] + positions[i + 6]) / 3 - point[0];
        const dy = (positions[i + 1] + positions[i + 4] + positions[i + 7]) / 3 - point[1];
        const dz = (positions[i + 2] + positions[i + 5] + positions[i + 8]) / 3 - point[2];
        if (dx * dx + dy * dy + dz * dz > radius * radius) continue;
        const ux = positions[i + 3] - positions[i], uy = positions[i + 4] - positions[i + 1], uz = positions[i + 5] - positions[i + 2];
        const vx = positions[i + 6] - positions[i], vy = positions[i + 7] - positions[i + 1], vz = positions[i + 8] - positions[i + 2];
        const n = [uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx]; // length = twice the area
        const len = Math.hypot(n[0], n[1], n[2]);
        if (!len || n[0] * normal[0] + n[1] * normal[1] + n[2] * normal[2] < minDot * len) continue;
        sum[0] += n[0]; sum[1] += n[1]; sum[2] += n[2];
      }
      const len = Math.hypot(sum[0], sum[1], sum[2]);
      if (!len) return normal; // triangles larger than the circle: the tapped one is all there is
      normal = sum.map((c) => c / len);
    }
    return normal;
  }

  /** A cut within `maxDegrees` of level becomes exactly level, so the new base lies flat on the print bed. */
  function levelNormal(normal, maxDegrees = 5) {
    return Math.abs(normal[2]) >= Math.cos((maxDegrees * Math.PI) / 180) ? [0, 0, Math.sign(normal[2])] : normal;
  }

  // ---------------------------------------------------------------------
  // Loops. Points are [x, y] in pixels until toNdc().
  // ---------------------------------------------------------------------

  const cross = (a, b, c) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);

  function area(loop) {
    let sum = 0;
    loop.forEach((p, i) => {
      const q = loop[(i + 1) % loop.length];
      sum += p[0] * q[1] - q[0] * p[1];
    });
    return Math.abs(sum) / 2;
  }

  /** True when segments ab and cd cross or touch. */
  function segmentsMeet(a, b, c, d) {
    const within = (p, q, r) =>
      Math.min(p[0], q[0]) <= r[0] && r[0] <= Math.max(p[0], q[0]) && Math.min(p[1], q[1]) <= r[1] && r[1] <= Math.max(p[1], q[1]);
    const d1 = Math.sign(cross(c, d, a)), d2 = Math.sign(cross(c, d, b));
    const d3 = Math.sign(cross(a, b, c)), d4 = Math.sign(cross(a, b, d));
    if (d1 * d2 < 0 && d3 * d4 < 0) return true;
    return (d1 === 0 && within(c, d, a)) || (d2 === 0 && within(c, d, b)) || (d3 === 0 && within(a, b, c)) || (d4 === 0 && within(a, b, d));
  }

  /** The first two edges that cross or touch although they are not neighbours, or null. */
  function findCrossing(loop) {
    const n = loop.length;
    for (let i = 0; i < n; i++) {
      for (let j = i + 2; j < n; j++) {
        if (i === 0 && j === n - 1) continue;
        if (segmentsMeet(loop[i], loop[i + 1], loop[j], loop[(j + 1) % n])) return [i, j];
      }
    }
    return null;
  }

  /** Drops repeated points, and points where the line turns straight back on itself. */
  function dropSpikes(loop) {
    const out = loop.slice();
    for (let i = 0; i < out.length && out.length > 2;) {
      const a = out[(i + out.length - 1) % out.length], b = out[i], c = out[(i + 1) % out.length];
      const same = a[0] === b[0] && a[1] === b[1];
      const foldsBack = cross(a, b, c) === 0 && (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1]) <= 0;
      if (same || foldsBack) {
        out.splice(i, 1);
        i = Math.max(0, i - 1);
      } else {
        i += 1;
      }
    }
    return out;
  }

  /** How far along ab (0 to 1) the line cd is met, or null if they do not cross. */
  function crossingAt(a, b, c, d) {
    if (!segmentsMeet(a, b, c, d)) return null;
    const slope = (b[0] - a[0]) * (d[1] - c[1]) - (b[1] - a[1]) * (d[0] - c[0]);
    return slope ? ((c[0] - a[0]) * (d[1] - c[1]) - (c[1] - a[1]) * (d[0] - c[0])) / slope : 0;
  }

  /**
   * The largest loop in a hand-drawn line, which nearly always crosses itself where it closes.
   * Follows the line, and each time it meets itself takes off the loop that just closed.
   */
  function largestLoop(line) {
    if (line.length < 3) return [];
    let best = [], bestArea = 0;
    const offer = (loop) => {
      const size = area(loop);
      if (size > bestArea) { best = loop; bestArea = size; }
    };
    let path = [line[0]];
    for (const next of [...line.slice(1), line[0]]) {
      for (;;) {
        const from = path[path.length - 1];
        let at = null, edge = -1;
        for (let k = next === line[0] ? 1 : 0; k < path.length - 2; k++) { // the closing line may end where the first one starts
          const t = crossingAt(from, next, path[k], path[k + 1]);
          if (t !== null && (at === null || t < at)) { at = t; edge = k; }
        }
        if (edge < 0) break;
        const meet = [from[0] + at * (next[0] - from[0]), from[1] + at * (next[1] - from[1])];
        offer([meet, ...path.slice(edge + 1)]);
        path = [...path.slice(0, edge + 1), meet];
      }
      path.push(next);
    }
    offer(path.slice(0, -1));
    return dropSpikes(best);
  }

  /** Removes points that move the line by less than `tolerance` (Douglas–Peucker). */
  function thinLine(points, tolerance) {
    if (points.length < 3) return points;
    const a = points[0], b = points[points.length - 1];
    const len = Math.hypot(b[0] - a[0], b[1] - a[1]);
    let far = 0, farDist = -1;
    for (let i = 1; i < points.length - 1; i++) {
      const dist = len ? Math.abs(cross(a, b, points[i])) / len : Math.hypot(points[i][0] - a[0], points[i][1] - a[1]);
      if (dist > farDist) { farDist = dist; far = i; }
    }
    if (farDist <= tolerance) return [a, b];
    return [...thinLine(points.slice(0, far + 1), tolerance).slice(0, -1), ...thinLine(points.slice(far), tolerance)];
  }

  const toNdc = (p, width, height) => [
    Number(((p[0] / width) * 2 - 1).toFixed(6)),
    Number((1 - (p[1] / height) * 2).toFixed(6)),
  ];

  /**
   * Turns a drawn line (pixels from the top left of the view) into the `polygon` of a lasso:
   * 3 to 256 points, no repeated end point, never crossing itself. Null if it encloses next to nothing.
   */
  function loopFromStroke(stroke, width, height) {
    const inView = stroke.filter((p) => p[0] >= 0 && p[0] <= width && p[1] >= 0 && p[1] <= height);
    const whole = largestLoop(thinLine(inView, 0.5));
    for (let tolerance = 0.75; tolerance < 50; tolerance *= 1.6) {
      const thin = largestLoop(thinLine([...whole, whole[0]].filter(Boolean), tolerance).slice(0, -1));
      if (thin.length < 3 || area(thin) < MIN_LOOP_AREA_PX) return null;
      const polygon = thin.map((p) => toNdc(p, width, height));
      if (polygon.length <= MAX_LOOP_POINTS && !findCrossing(polygon) && dropSpikes(polygon).length === polygon.length) return polygon;
    }
    return null;
  }

  // ---------------------------------------------------------------------
  // Rigid 4×4 alignment transforms (row-major [R | t; 0 | 1] from Studio)
  // ---------------------------------------------------------------------

  /** Validate and clone a row-major 4×4 proper rigid transform matrix, or return null. */
  function parseRigid4x4(raw) {
    if (!Array.isArray(raw) || raw.length !== 4) return null;
    const m = [];
    for (let r = 0; r < 4; r++) {
      const row = raw[r];
      if (!Array.isArray(row) || row.length !== 4) return null;
      const outRow = [];
      for (let c = 0; c < 4; c++) {
        const v = row[c];
        if (typeof v !== "number" || !Number.isFinite(v)) return null;
        outRow.push(v);
      }
      m.push(outRow);
    }
    if (
      Math.abs(m[3][0]) > 1e-3 ||
      Math.abs(m[3][1]) > 1e-3 ||
      Math.abs(m[3][2]) > 1e-3 ||
      Math.abs(m[3][3] - 1) > 1e-3
    ) {
      return null;
    }
    // Check R^T R ≈ I and det(R) ≈ +1 (no reflections or scaling)
    for (let i = 0; i < 3; i++) {
      for (let j = 0; j < 3; j++) {
        const dot = m[0][i] * m[0][j] + m[1][i] * m[1][j] + m[2][i] * m[2][j];
        const expected = i === j ? 1 : 0;
        if (Math.abs(dot - expected) >= 1e-2) return null;
      }
    }
    const det =
      m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) -
      m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0]) +
      m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]);
    if (Math.abs(det - 1) >= 1e-2) return null;
    return m;
  }

  /** Invert a row-major 4×4 rigid transform: [R^T | -R^T t; 0 | 1]. */
  function invertRigid4x4(m) {
    const rt = [
      [m[0][0], m[1][0], m[2][0]],
      [m[0][1], m[1][1], m[2][1]],
      [m[0][2], m[1][2], m[2][2]],
    ];
    const t = [m[0][3], m[1][3], m[2][3]];
    const z = (v) => (v === 0 ? 0 : v);
    return [
      [z(rt[0][0]), z(rt[0][1]), z(rt[0][2]), z(-(rt[0][0] * t[0] + rt[0][1] * t[1] + rt[0][2] * t[2]))],
      [z(rt[1][0]), z(rt[1][1]), z(rt[1][2]), z(-(rt[1][0] * t[0] + rt[1][1] * t[1] + rt[1][2] * t[2]))],
      [z(rt[2][0]), z(rt[2][1]), z(rt[2][2]), z(-(rt[2][0] * t[0] + rt[2][1] * t[1] + rt[2][2] * t[2]))],
      [0, 0, 0, 1],
    ];
  }

  /** Convert a 4×4 row-major matrix to a 16-element column-major array for THREE.Matrix4.fromArray. */
  function rowMajorToColMajor(m) {
    const out = new Array(16);
    for (let col = 0; col < 4; col++) {
      for (let row = 0; row < 4; row++) {
        out[col * 4 + row] = m[row][col];
      }
    }
    return out;
  }

  /**
   * Reframe an orbit camera when switching between two centered meshes of different scales
   * (e.g. a 260 mm CAD solid vs a 522 mm uncalibrated raw scan), preserving the exact unit
   * viewing direction while scaling orbit distance proportionally to max dimension.
   */
  function reframeCameraSameAngle(prevCamPos, prevTarget, prevSize, nextSize) {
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

  // ---------------------------------------------------------------------
  // State from Studio
  // ---------------------------------------------------------------------

  /** Answers and broadcasts can arrive out of order, so an older state must not replace a newer one. */
  function isOlderState(next, current) {
    return Boolean(current) && next.seq < current.seq;
  }

  return {
    stlToViewMatrix, stlToClipMatrix, viewToStlPoint, viewToStlDirection, averageNormal, levelNormal, loopFromStroke, isOlderState,
    parseRigid4x4, invertRigid4x4, rowMajorToColMajor, reframeCameraSameAngle,
  };
});
