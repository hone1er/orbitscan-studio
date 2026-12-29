// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it } from "node:test";
import assert from "node:assert/strict";

import { buildCreasedGeometryData, applyCreaseNormals } from "../frontend/assets/js/crease_normals.js";

function makeIndexedCube(size = 10) {
  const h = size / 2;
  const positions = new Float32Array([
    -h, -h, -h, // 0
    h, -h, -h,  // 1
    h, h, -h,   // 2
    -h, h, -h,  // 3
    -h, -h, h,  // 4
    h, -h, h,   // 5
    h, h, h,    // 6
    -h, h, h,   // 7
  ]);
  // Outward CCW winding
  const indices = new Uint32Array([
    0, 2, 1, 0, 3, 2, // -Z
    4, 5, 6, 4, 6, 7, // +Z
    0, 1, 5, 0, 5, 4, // -Y
    2, 3, 7, 2, 7, 6, // +Y
    0, 4, 7, 0, 7, 3, // -X
    1, 2, 6, 1, 6, 5, // +X
  ]);
  return { positions, indices };
}

function makeSmoothCylinder(segments = 24, radius = 10, height = 20) {
  // Open cylinder barrel (2 rings + 1 middle ring so middle ring has purely smooth neighbors)
  const rings = [-height / 2, 0, height / 2];
  const positions = [];
  for (const z of rings) {
    for (let i = 0; i < segments; i += 1) {
      const a = (2 * Math.PI * i) / segments;
      positions.push(radius * Math.cos(a), radius * Math.sin(a), z);
    }
  }
  // Add bottom center and top center for 90-deg flat end caps
  const botCenter = rings.length * segments;
  const topCenter = botCenter + 1;
  positions.push(0, 0, -height / 2);
  positions.push(0, 0, height / 2);

  const indices = [];
  // Side bands
  for (let r = 0; r < rings.length - 1; r += 1) {
    const r0 = r * segments;
    const r1 = (r + 1) * segments;
    for (let i = 0; i < segments; i += 1) {
      const j = (i + 1) % segments;
      indices.push(r0 + i, r0 + j, r1 + j);
      indices.push(r0 + i, r1 + j, r1 + i);
    }
  }
  // Bottom cap (-Z) and top cap (+Z)
  const topRing = (rings.length - 1) * segments;
  for (let i = 0; i < segments; i += 1) {
    const j = (i + 1) % segments;
    indices.push(botCenter, j, i);
    indices.push(topCenter, topRing + i, topRing + j);
  }

  return {
    positions: Float32Array.from(positions),
    indices: Uint32Array.from(indices),
    segments,
    radius,
    height,
  };
}

describe("crease_normals.js", () => {
  it("splits an indexed cube cleanly into 24 vertices / 12 triangles with orthogonal unit normals", () => {
    const { positions, indices } = makeIndexedCube(20);
    const out = buildCreasedGeometryData({ positions, indices, creaseAngleDeg: 35 });

    assert.equal(out.faceCount, 12);
    assert.equal(out.vertexCount, 24);
    assert.equal(out.indices.length, 36);
    assert.equal(out.positions.length, 24 * 3);
    assert.equal(out.normals.length, 24 * 3);
    assert.equal(out.vertexColors, null);

    // Every triangle must have all 3 corner normals strictly equal to its unit face normal
    for (let f = 0; f < out.faceCount; f += 1) {
      const ia = out.indices[f * 3];
      const ib = out.indices[f * 3 + 1];
      const ic = out.indices[f * 3 + 2];

      const ax = out.positions[ia * 3], ay = out.positions[ia * 3 + 1], az = out.positions[ia * 3 + 2];
      const bx = out.positions[ib * 3], by = out.positions[ib * 3 + 1], bz = out.positions[ib * 3 + 2];
      const cx = out.positions[ic * 3], cy = out.positions[ic * 3 + 1], cz = out.positions[ic * 3 + 2];

      const abx = bx - ax, aby = by - ay, abz = bz - az;
      const acx = cx - ax, acy = cy - ay, acz = cz - az;
      let fx = aby * acz - abz * acy;
      let fy = abz * acx - abx * acz;
      let fz = abx * acy - aby * acx;
      const flen = Math.hypot(fx, fy, fz);
      fx /= flen;
      fy /= flen;
      fz /= flen;

      for (const vid of [ia, ib, ic]) {
        const nx = out.normals[vid * 3];
        const ny = out.normals[vid * 3 + 1];
        const nz = out.normals[vid * 3 + 2];
        assert.ok(Math.abs(Math.hypot(nx, ny, nz) - 1) < 1e-5);
        assert.ok(Math.abs(nx - fx) < 1e-5, `nx=${nx} expected ${fx}`);
        assert.ok(Math.abs(ny - fy) < 1e-5, `ny=${ny} expected ${fy}`);
        assert.ok(Math.abs(nz - fz) < 1e-5, `nz=${nz} expected ${fz}`);
      }
    }
  });

  it("welds non-indexed triangle soup and splits sharp creases cleanly", () => {
    const { positions, indices } = makeIndexedCube(10);
    // Expand into non-indexed triangle soup (36 vertices)
    const soup = new Float32Array(indices.length * 3);
    for (let i = 0; i < indices.length; i += 1) {
      const v = indices[i] * 3;
      soup[i * 3] = positions[v];
      soup[i * 3 + 1] = positions[v + 1];
      soup[i * 3 + 2] = positions[v + 2];
    }
    const out = buildCreasedGeometryData({ positions: soup, indices: null, creaseAngleDeg: 35 });
    assert.equal(out.faceCount, 12);
    assert.equal(out.vertexCount, 24);
  });

  it("keeps smooth curved cylinder side walls smoothly averaged (<= 35 deg) while splitting 90 deg end caps", () => {
    const cyl = makeSmoothCylinder(24, 15, 30);
    const out = buildCreasedGeometryData({
      positions: cyl.positions,
      indices: cyl.indices,
      creaseAngleDeg: 35,
    });

    // Middle ring has 24 vertices (unsplit); top/bottom rings split into 2 each (side + cap) = 96; + 2 cap centers = 122
    assert.equal(out.vertexCount, 24 + 24 * 2 + 24 * 2 + 2);

    // Check every output vertex on z = 0 (middle ring) has smooth radial normal (x/R, y/R, 0)
    let midRingCount = 0;
    let capVertCount = 0;
    for (let v = 0; v < out.vertexCount; v += 1) {
      const x = out.positions[v * 3];
      const y = out.positions[v * 3 + 1];
      const z = out.positions[v * 3 + 2];
      const nx = out.normals[v * 3];
      const ny = out.normals[v * 3 + 1];
      const nz = out.normals[v * 3 + 2];
      if (Math.abs(z) < 1e-4) {
        midRingCount += 1;
        const r = Math.hypot(x, y);
        const dot = (x / r) * nx + (y / r) * ny;
        assert.ok(dot > 0.999, `Expected radial normal on smooth cylinder wall, got dot=${dot}`);
        assert.ok(Math.abs(nz) < 1e-4, `Expected nz=0 on cylinder wall, got ${nz}`);
      } else if (Math.abs(Math.abs(nz) - 1) < 1e-4) {
        capVertCount += 1;
      }
    }
    assert.equal(midRingCount, 24);
    assert.equal(capVertCount, 24 * 2 + 2);
  });

  it("preserves vertexColors across crease splits and works with applyCreaseNormals wrapper", () => {
    const { positions, indices } = makeIndexedCube(10);
    // Assign unique RGB color to each of the 8 original corners
    const vertexColors = new Float32Array(8 * 3);
    for (let v = 0; v < 8; v += 1) {
      vertexColors[v * 3] = (v + 1) / 8;
      vertexColors[v * 3 + 1] = (8 - v) / 8;
      vertexColors[v * 3 + 2] = ((v * 3) % 8) / 8;
    }

    const out = buildCreasedGeometryData({
      positions,
      indices,
      creaseAngleDeg: 35,
      vertexColors,
    });

    assert.ok(out.vertexColors instanceof Float32Array);
    assert.equal(out.vertexColors.length, 24 * 3);

    // Every split vertex must retain the exact RGB of its original position corner
    for (let f = 0; f < 12; f += 1) {
      for (let c = 0; c < 3; c += 1) {
        const origV = indices[f * 3 + c];
        const newV = out.indices[f * 3 + c];
        for (let ch = 0; ch < 3; ch += 1) {
          assert.ok(
            Math.abs(out.vertexColors[newV * 3 + ch] - vertexColors[origV * 3 + ch]) < 1e-6,
            `Color mismatch at face ${f} corner ${c} channel ${ch}`
          );
        }
      }
    }

    // Test Three.js wrapper applyCreaseNormals with a lightweight BufferGeometry stub
    class FakeBufferAttribute {
      constructor(array, itemSize) {
        this.array = array;
        this.itemSize = itemSize;
        this.count = Math.floor(array.length / itemSize);
      }
    }
    let sphereComputed = false;
    const attrs = {
      position: new FakeBufferAttribute(positions, 3),
      color: new FakeBufferAttribute(vertexColors, 3),
    };
    const fakeGeom = {
      index: new FakeBufferAttribute(indices, 1),
      getAttribute: (name) => attrs[name] || null,
      setAttribute: (name, attr) => {
        attrs[name] = attr;
      },
      getIndex: () => fakeGeom.index,
      setIndex: (idx) => {
        fakeGeom.index = idx;
      },
      computeBoundingSphere: () => {
        sphereComputed = true;
      },
      computeVertexNormals: () => {
        throw new Error("Should not fall back to computeVertexNormals for valid geometry");
      },
    };

    const ret = applyCreaseNormals(fakeGeom, { BufferAttribute: FakeBufferAttribute }, 35);
    assert.equal(ret, fakeGeom);
    assert.equal(sphereComputed, true);
    assert.equal(attrs.position.count, 24);
    assert.equal(attrs.normal.count, 24);
    assert.equal(attrs.color.count, 24);
    assert.equal(fakeGeom.index.count, 36);
  });

  it("handles high-valence fan vertices (> 256 incident faces) in O(deg) without stalling", () => {
    const fanCount = 300;
    const positions = new Float32Array((fanCount + 1) * 3);
    // Apex at (0, 0, 1)
    positions[0] = 0;
    positions[1] = 0;
    positions[2] = 1;
    for (let i = 0; i < fanCount; i += 1) {
      const a = (i / fanCount) * Math.PI * 2;
      const o = (i + 1) * 3;
      positions[o] = Math.cos(a);
      positions[o + 1] = Math.sin(a);
      positions[o + 2] = 0;
    }
    const indices = new Uint32Array(fanCount * 3);
    for (let i = 0; i < fanCount; i += 1) {
      const o = i * 3;
      indices[o] = 0;
      indices[o + 1] = 1 + i;
      indices[o + 2] = 1 + ((i + 1) % fanCount);
    }

    const t0 = Date.now();
    const out = buildCreasedGeometryData({ positions, indices, creaseAngleDeg: 35 });
    const dtMs = Date.now() - t0;
    assert.ok(dtMs < 1000, `Expected fast O(deg) fallback, took ${dtMs} ms`);
    assert.equal(out.faceCount, fanCount);
    // Apex normal points cleanly along +Z (0, 0, 1)
    const apexIdx = out.indices[0];
    assert.ok(Math.abs(out.normals[apexIdx * 3 + 0]) < 1e-4);
    assert.ok(Math.abs(out.normals[apexIdx * 3 + 1]) < 1e-4);
    assert.ok(Math.abs(out.normals[apexIdx * 3 + 2] - 1.0) < 1e-4);
  });
});
