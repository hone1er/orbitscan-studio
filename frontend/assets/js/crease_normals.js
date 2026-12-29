// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Zero-dependency dihedral crease-angle vertex splitting and area-weighted smooth normals.
 * Splits vertices across sharp mechanical creases (> creaseAngleDeg) while smoothly averaging
 * area-weighted face normals across curved fillets and organic surfaces (<= creaseAngleDeg).
 */

const WELD_QUANT = 1e4;

function _toFloat32(arr) {
  if (arr instanceof Float32Array) return arr;
  return Float32Array.from(arr);
}

function _toUint32(arr) {
  if (arr instanceof Uint32Array) return arr;
  return Uint32Array.from(arr);
}

/**
 * Weld non-indexed triangle soup (e.g. from Three.js STLLoader) by quantized position so
 * smooth curved faces share vertices before dihedral smoothing-group classification.
 */
function _weldNonIndexed(pos, colors) {
  const rawVerts = Math.floor(pos.length / 3);
  const hasColors = Boolean(colors && colors.length >= rawVerts * 3);
  const map = new Map();
  const outPos = [];
  const outColors = hasColors ? [] : null;
  const outIdx = new Uint32Array(rawVerts);
  let nextId = 0;

  for (let i = 0; i < rawVerts; i += 1) {
    const o = i * 3;
    const x = pos[o];
    const y = pos[o + 1];
    const z = pos[o + 2];
    const key = `${Math.round(x * WELD_QUANT)},${Math.round(y * WELD_QUANT)},${Math.round(z * WELD_QUANT)}`;
    let vid = map.get(key);
    if (vid === undefined) {
      vid = nextId;
      nextId += 1;
      map.set(key, vid);
      outPos.push(x, y, z);
      if (hasColors) {
        outColors.push(colors[o], colors[o + 1], colors[o + 2]);
      }
    }
    outIdx[i] = vid;
  }

  return {
    positions: Float32Array.from(outPos),
    indices: outIdx,
    vertexColors: hasColors ? Float32Array.from(outColors) : null,
  };
}

/**
 * Build crease-split indexed geometry arrays with area-weighted smooth normals per smoothing group.
 *
 * @param {object} params
 * @param {Float32Array|number[]} params.positions - Flat xyz vertex coordinates (3 * V)
 * @param {Uint32Array|Uint16Array|number[]|null} [params.indices=null] - Triangle indices (3 * F), or null for triangle soup
 * @param {number} [params.creaseAngleDeg=35] - Dihedral angle threshold in degrees; edges above this angle are split
 * @param {Float32Array|number[]|null} [params.vertexColors=null] - Optional flat RGB vertex colors (3 * V)
 * @returns {{
 *   positions: Float32Array,
 *   normals: Float32Array,
 *   indices: Uint32Array,
 *   vertexColors: Float32Array|null,
 *   vertexCount: number,
 *   faceCount: number,
 *   splitCount: number
 * }}
 */
export function buildCreasedGeometryData({
  positions,
  indices = null,
  creaseAngleDeg = 35,
  vertexColors = null,
} = {}) {
  if (!positions || positions.length < 9) {
    return {
      positions: new Float32Array(0),
      normals: new Float32Array(0),
      indices: new Uint32Array(0),
      vertexColors: vertexColors ? new Float32Array(0) : null,
      vertexCount: 0,
      faceCount: 0,
      splitCount: 0,
    };
  }

  let srcPos = _toFloat32(positions);
  let srcColors = vertexColors && vertexColors.length > 0 ? _toFloat32(vertexColors) : null;
  let srcIdx;

  if (indices && indices.length > 0) {
    srcIdx = _toUint32(indices);
  } else {
    const welded = _weldNonIndexed(srcPos, srcColors);
    srcPos = welded.positions;
    srcIdx = welded.indices;
    srcColors = welded.vertexColors;
  }

  const numVerts = Math.floor(srcPos.length / 3);
  const numFaces = Math.floor(srcIdx.length / 3);
  const hasColors = Boolean(srcColors && srcColors.length >= numVerts * 3);

  if (numVerts === 0 || numFaces === 0) {
    return {
      positions: new Float32Array(0),
      normals: new Float32Array(0),
      indices: new Uint32Array(0),
      vertexColors: hasColors ? new Float32Array(0) : null,
      vertexCount: 0,
      faceCount: 0,
      splitCount: 0,
    };
  }

  // 1. Compute per-face area-weighted normals (cross product) and unit normals
  const faceAreaNormals = new Float32Array(numFaces * 3);
  const faceUnitNormals = new Float32Array(numFaces * 3);
  const vertCounts = new Uint32Array(numVerts);

  for (let f = 0; f < numFaces; f += 1) {
    const fi = f * 3;
    const ia = srcIdx[fi];
    const ib = srcIdx[fi + 1];
    const ic = srcIdx[fi + 2];
    if (ia >= numVerts || ib >= numVerts || ic >= numVerts) {
      throw new RangeError(`Triangle ${f} references out-of-range vertex index`);
    }
    vertCounts[ia] += 1;
    vertCounts[ib] += 1;
    vertCounts[ic] += 1;

    const oa = ia * 3;
    const ob = ib * 3;
    const oc = ic * 3;
    const abx = srcPos[ob] - srcPos[oa];
    const aby = srcPos[ob + 1] - srcPos[oa + 1];
    const abz = srcPos[ob + 2] - srcPos[oa + 2];
    const acx = srcPos[oc] - srcPos[oa];
    const acy = srcPos[oc + 1] - srcPos[oa + 1];
    const acz = srcPos[oc + 2] - srcPos[oa + 2];

    const cx = aby * acz - abz * acy;
    const cy = abz * acx - abx * acz;
    const cz = abx * acy - aby * acx;
    faceAreaNormals[fi] = cx;
    faceAreaNormals[fi + 1] = cy;
    faceAreaNormals[fi + 2] = cz;

    const len = Math.hypot(cx, cy, cz);
    if (len > 1e-12) {
      faceUnitNormals[fi] = cx / len;
      faceUnitNormals[fi + 1] = cy / len;
      faceUnitNormals[fi + 2] = cz / len;
    } else {
      faceUnitNormals[fi] = 0;
      faceUnitNormals[fi + 1] = 0;
      faceUnitNormals[fi + 2] = 1;
    }
  }

  // 2. Build CSR adjacency: vertex -> list of incident corners (3 * face + cornerIdx)
  const offsets = new Uint32Array(numVerts + 1);
  for (let v = 0; v < numVerts; v += 1) {
    offsets[v + 1] = offsets[v] + vertCounts[v];
  }
  const incidentCorners = new Uint32Array(offsets[numVerts]);
  const cursor = new Uint32Array(offsets.subarray(0, numVerts));
  for (let f = 0; f < numFaces; f += 1) {
    const fi = f * 3;
    const ia = srcIdx[fi];
    const ib = srcIdx[fi + 1];
    const ic = srcIdx[fi + 2];
    incidentCorners[cursor[ia]++] = fi;
    incidentCorners[cursor[ib]++] = fi + 1;
    incidentCorners[cursor[ic]++] = fi + 2;
  }

  // 3. Classify per-vertex incident faces into dihedral smoothing groups via BFS
  const clampedAngle = Math.max(0, Math.min(180, Number.isFinite(Number(creaseAngleDeg)) ? Number(creaseAngleDeg) : 35));
  const cosThresh = Math.cos((clampedAngle * Math.PI) / 180) - 1e-6;

  const outIndices = new Uint32Array(numFaces * 3);
  const outPosList = [];
  const outNormList = [];
  const outColorList = hasColors ? [] : null;
  const MAX_SMOOTH_VALENCE = 256;
  const visited = new Uint8Array(MAX_SMOOTH_VALENCE);
  const queue = new Int32Array(MAX_SMOOTH_VALENCE);
  let outVertCount = 0;
  let splitCount = 0;

  for (let v = 0; v < numVerts; v += 1) {
    const start = offsets[v];
    const end = offsets[v + 1];
    const deg = end - start;
    if (deg === 0) continue;

    const vo = v * 3;
    const px = srcPos[vo];
    const py = srcPos[vo + 1];
    const pz = srcPos[vo + 2];
    const cr = hasColors ? srcColors[vo] : 0;
    const cg = hasColors ? srcColors[vo + 1] : 0;
    const cb = hasColors ? srcColors[vo + 2] : 0;

    // Guard pathological high-valence fan vertices against O(deg^2) BFS stalls.
    if (deg > MAX_SMOOTH_VALENCE) {
      let ax = 0;
      let ay = 0;
      let az = 0;
      let ux = 0;
      let uy = 0;
      let uz = 0;
      for (let i = 0; i < deg; i += 1) {
        const curFace = Math.floor(incidentCorners[start + i] / 3);
        const cfo = curFace * 3;
        ax += faceAreaNormals[cfo];
        ay += faceAreaNormals[cfo + 1];
        az += faceAreaNormals[cfo + 2];
        ux += faceUnitNormals[cfo];
        uy += faceUnitNormals[cfo + 1];
        uz += faceUnitNormals[cfo + 2];
      }
      let nx = ax;
      let ny = ay;
      let nz = az;
      let nLen = Math.hypot(nx, ny, nz);
      if (nLen <= 1e-12) {
        nx = ux;
        ny = uy;
        nz = uz;
        nLen = Math.hypot(nx, ny, nz);
      }
      if (nLen > 1e-12) {
        nx /= nLen;
        ny /= nLen;
        nz /= nLen;
      } else {
        nx = 0;
        ny = 0;
        nz = 1;
      }
      const outVid = outVertCount;
      outVertCount += 1;
      outPosList.push(px, py, pz);
      outNormList.push(nx, ny, nz);
      if (hasColors) {
        outColorList.push(cr, cg, cb);
      }
      for (let i = 0; i < deg; i += 1) {
        outIndices[incidentCorners[start + i]] = outVid;
      }
      continue;
    }

    visited.fill(0, 0, deg);
    let groupsForVertex = 0;

    for (let i = 0; i < deg; i += 1) {
      if (visited[i]) continue;
      groupsForVertex += 1;

      queue[0] = i;
      visited[i] = 1;
      let qHead = 0;
      let qTail = 1;
      let ax = 0;
      let ay = 0;
      let az = 0;
      let ux = 0;
      let uy = 0;
      let uz = 0;

      while (qHead < qTail) {
        const curLocal = queue[qHead++];
        const curCorner = incidentCorners[start + curLocal];
        const curFace = Math.floor(curCorner / 3);
        const cfo = curFace * 3;
        const fnx = faceUnitNormals[cfo];
        const fny = faceUnitNormals[cfo + 1];
        const fnz = faceUnitNormals[cfo + 2];

        ax += faceAreaNormals[cfo];
        ay += faceAreaNormals[cfo + 1];
        az += faceAreaNormals[cfo + 2];
        ux += fnx;
        uy += fny;
        uz += fnz;

        for (let j = 0; j < deg; j += 1) {
          if (visited[j]) continue;
          const nbCorner = incidentCorners[start + j];
          const nbFace = Math.floor(nbCorner / 3);
          const nfo = nbFace * 3;
          const dot =
            fnx * faceUnitNormals[nfo] +
            fny * faceUnitNormals[nfo + 1] +
            fnz * faceUnitNormals[nfo + 2];
          if (dot >= cosThresh) {
            visited[j] = 1;
            queue[qTail++] = j;
          }
        }
      }

      let nx = ax;
      let ny = ay;
      let nz = az;
      let nLen = Math.hypot(nx, ny, nz);
      if (nLen <= 1e-12) {
        nx = ux;
        ny = uy;
        nz = uz;
        nLen = Math.hypot(nx, ny, nz);
      }
      if (nLen > 1e-12) {
        nx /= nLen;
        ny /= nLen;
        nz /= nLen;
      } else {
        nx = 0;
        ny = 0;
        nz = 1;
      }

      const outVid = outVertCount;
      outVertCount += 1;
      outPosList.push(px, py, pz);
      outNormList.push(nx, ny, nz);
      if (hasColors) {
        outColorList.push(cr, cg, cb);
      }

      for (let q = 0; q < qTail; q += 1) {
        const corner = incidentCorners[start + queue[q]];
        outIndices[corner] = outVid;
      }
    }

    if (groupsForVertex > 1) {
      splitCount += groupsForVertex - 1;
    }
  }

  return {
    positions: Float32Array.from(outPosList),
    normals: Float32Array.from(outNormList),
    indices: outIndices,
    vertexColors: hasColors ? Float32Array.from(outColorList) : null,
    vertexCount: outVertCount,
    faceCount: numFaces,
    splitCount,
  };
}

/**
 * Apply crease-split area-weighted normals in place to a Three.js BufferGeometry.
 *
 * @param {object} geom - Three.js BufferGeometry instance
 * @param {object} threeMod - Three.js module providing `BufferAttribute`
 * @param {number} [creaseAngleDeg=35] - Dihedral angle threshold in degrees
 * @returns {object} The mutated BufferGeometry
 */
export function applyCreaseNormals(geom, threeMod, creaseAngleDeg = 35) {
  if (!geom || !threeMod || typeof threeMod.BufferAttribute !== "function") {
    return geom;
  }
  const posAttr = geom.getAttribute?.("position");
  if (!posAttr || !posAttr.array || posAttr.array.length < 9) {
    geom.computeVertexNormals?.();
    return geom;
  }
  const idxAttr = geom.getIndex?.() || geom.index || null;
  const colorAttr = geom.getAttribute?.("color") || null;

  const data = buildCreasedGeometryData({
    positions: posAttr.array,
    indices: idxAttr?.array || null,
    creaseAngleDeg,
    vertexColors: colorAttr?.array || null,
  });

  if (data.vertexCount === 0 || data.faceCount === 0) {
    geom.computeVertexNormals?.();
    return geom;
  }

  geom.setAttribute("position", new threeMod.BufferAttribute(data.positions, 3));
  geom.setAttribute("normal", new threeMod.BufferAttribute(data.normals, 3));
  geom.setIndex(new threeMod.BufferAttribute(data.indices, 1));
  if (data.vertexColors) {
    geom.setAttribute("color", new threeMod.BufferAttribute(data.vertexColors, 3));
  }
  geom.computeBoundingSphere?.();
  return geom;
}
