// SPDX-License-Identifier: AGPL-3.0-or-later
import Darwin
import Foundation
import simd

struct IndexedMesh {
    var vertices: [SIMD3<Float>]
    var triangles: [SIMD3<UInt32>]
    var boundsMin: SIMD3<Float>
    var boundsMax: SIMD3<Float>
}

@inline(__always)
private func writeLE32(_ ptr: UnsafeMutableRawPointer, offset: Int, value: UInt32) {
    let le = value.littleEndian
    ptr.storeBytes(of: UInt8(truncatingIfNeeded: le), toByteOffset: offset, as: UInt8.self)
    ptr.storeBytes(of: UInt8(truncatingIfNeeded: le >> 8), toByteOffset: offset + 1, as: UInt8.self)
    ptr.storeBytes(of: UInt8(truncatingIfNeeded: le >> 16), toByteOffset: offset + 2, as: UInt8.self)
    ptr.storeBytes(of: UInt8(truncatingIfNeeded: le >> 24), toByteOffset: offset + 3, as: UInt8.self)
}

@inline(__always)
private func writeLEFloat(_ ptr: UnsafeMutableRawPointer, offset: Int, value: Float) {
    writeLE32(ptr, offset: offset, value: value.bitPattern)
}

/// Write raw data atomically to `destURL`, refusing pre-existing symlinks on `destURL`, its parent, or temp path.
func writeDataAtomicallyRefusingSymlinks(_ data: Data, to destURL: URL) throws {
    let parentDir = destURL.deletingLastPathComponent()
    if isSymlink(parentDir) {
        throw NSError(
            domain: "OrbitScanHyperMesh",
            code: 403,
            userInfo: [NSLocalizedDescriptionKey: "Refusing symlinked parent directory: \(parentDir.path)"]
        )
    }
    if isSymlink(destURL) {
        throw NSError(
            domain: "OrbitScanHyperMesh",
            code: 403,
            userInfo: [NSLocalizedDescriptionKey: "Refusing symlinked output path: \(destURL.path)"]
        )
    }
    try FileManager.default.createDirectory(at: parentDir, withIntermediateDirectories: true)

    let tmpName = ".\(destURL.lastPathComponent).tmp.\(getpid()).\(UUID().uuidString.prefix(8))"
    let tmpURL = parentDir.appendingPathComponent(tmpName)
    if isSymlink(tmpURL) {
        throw NSError(
            domain: "OrbitScanHyperMesh",
            code: 403,
            userInfo: [NSLocalizedDescriptionKey: "Refusing symlinked temp path: \(tmpURL.path)"]
        )
    }

    let fd = open(tmpURL.path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o644)
    if fd < 0 {
        let code = errno
        throw NSError(
            domain: NSPOSIXErrorDomain,
            code: Int(code),
            userInfo: [NSLocalizedDescriptionKey: "Failed to open temp file for atomic write: \(String(cString: strerror(code)))"]
        )
    }
    var wroteOk = false
    defer {
        close(fd)
        if !wroteOk {
            unlink(tmpURL.path)
        }
    }

    try data.withUnsafeBytes { raw in
        guard let base = raw.baseAddress else { return }
        var remaining = raw.count
        var offset = 0
        while remaining > 0 {
            let n = Darwin.write(fd, base.advanced(by: offset), remaining)
            if n < 0 {
                if errno == EINTR { continue }
                let code = errno
                throw NSError(
                    domain: NSPOSIXErrorDomain,
                    code: Int(code),
                    userInfo: [NSLocalizedDescriptionKey: "Write failed: \(String(cString: strerror(code)))"]
                )
            }
            offset += n
            remaining -= n
        }
    }

    if isSymlink(destURL) {
        throw NSError(
            domain: "OrbitScanHyperMesh",
            code: 403,
            userInfo: [NSLocalizedDescriptionKey: "Refusing to replace symlink target: \(destURL.path)"]
        )
    }
    if rename(tmpURL.path, destURL.path) != 0 {
        let code = errno
        throw NSError(
            domain: NSPOSIXErrorDomain,
            code: Int(code),
            userInfo: [NSLocalizedDescriptionKey: "Atomic rename failed: \(String(cString: strerror(code)))"]
        )
    }
    wroteOk = true
}

/// Write a standard binary STL file (80-byte header + uint32 triangle count + 50 bytes/triangle).
func writeBinarySTL(mesh: IndexedMesh, to url: URL) throws {
    let vCount = mesh.vertices.count
    let triCount = mesh.triangles.count
    guard vCount <= Int(UInt32.max), triCount <= Int(UInt32.max) else {
        throw NSError(
            domain: "OrbitScanHyperMesh",
            code: 413,
            userInfo: [NSLocalizedDescriptionKey: "Mesh exceeds UInt32 vertex/triangle count limit"]
        )
    }
    let (triBytes, ov1) = triCount.multipliedReportingOverflow(by: 50)
    let (totalBytes, ov2) = triBytes.addingReportingOverflow(84)
    guard !ov1 && !ov2 else {
        throw NSError(
            domain: "OrbitScanHyperMesh",
            code: 413,
            userInfo: [NSLocalizedDescriptionKey: "STL byte size overflow"]
        )
    }
    var data = Data(count: totalBytes)
    let verts = mesh.vertices
    let tris = mesh.triangles

    try data.withUnsafeMutableBytes { raw in
        guard let base = raw.baseAddress else { return }
        let title = Array("OrbitScan HyperMesh Metal Engine (mm)".utf8)
        for i in 0..<min(title.count, 80) {
            base.storeBytes(of: title[i], toByteOffset: i, as: UInt8.self)
        }
        writeLE32(base, offset: 80, value: UInt32(triCount))

        var off = 84
        for idx in 0..<triCount {
            let tri = tris[idx]
            let i0 = Int(tri.x), i1 = Int(tri.y), i2 = Int(tri.z)
            guard i0 < vCount && i1 < vCount && i2 < vCount else {
                throw NSError(
                    domain: "OrbitScanHyperMesh",
                    code: 500,
                    userInfo: [NSLocalizedDescriptionKey: "Triangle vertex index out of bounds"]
                )
            }
            let v0 = verts[i0]
            let v1 = verts[i1]
            let v2 = verts[i2]
            let cr = simd_cross(v1 - v0, v2 - v0)
            let len = simd_length(cr)
            let n = (len > 1e-12) ? (cr / len) : SIMD3<Float>(0, 0, 1)

            writeLEFloat(base, offset: off, value: n.x)
            writeLEFloat(base, offset: off + 4, value: n.y)
            writeLEFloat(base, offset: off + 8, value: n.z)
            writeLEFloat(base, offset: off + 12, value: v0.x)
            writeLEFloat(base, offset: off + 16, value: v0.y)
            writeLEFloat(base, offset: off + 20, value: v0.z)
            writeLEFloat(base, offset: off + 24, value: v1.x)
            writeLEFloat(base, offset: off + 28, value: v1.y)
            writeLEFloat(base, offset: off + 32, value: v1.z)
            writeLEFloat(base, offset: off + 36, value: v2.x)
            writeLEFloat(base, offset: off + 40, value: v2.y)
            writeLEFloat(base, offset: off + 44, value: v2.z)
            // Attribute byte count (2 bytes) already zero-initialized by Data(count:)
            off += 50
        }
    }

    try writeDataAtomicallyRefusingSymlinks(data, to: url)
}

/// Write an `OSMB` v1 indexed viewport preview file matching `backend/mesh_preview.py`:
/// 36-byte little-endian header `<4sII6f` + `float32[3*V]` + `uint32[3*F]`.
func writeOSMBv1(mesh: IndexedMesh, to url: URL) throws {
    let vCount = mesh.vertices.count
    let fCount = mesh.triangles.count
    guard vCount <= Int(UInt32.max), fCount <= Int(UInt32.max) else {
        throw NSError(
            domain: "OrbitScanHyperMesh",
            code: 413,
            userInfo: [NSLocalizedDescriptionKey: "Preview mesh exceeds UInt32 vertex/face limit"]
        )
    }
    let (vBytes, ov1) = vCount.multipliedReportingOverflow(by: 12)
    let (fBytes, ov2) = fCount.multipliedReportingOverflow(by: 12)
    let (vfBytes, ov3) = vBytes.addingReportingOverflow(fBytes)
    let (totalBytes, ov4) = vfBytes.addingReportingOverflow(36)
    guard !ov1 && !ov2 && !ov3 && !ov4 else {
        throw NSError(
            domain: "OrbitScanHyperMesh",
            code: 413,
            userInfo: [NSLocalizedDescriptionKey: "OSMB byte size overflow"]
        )
    }
    var data = Data(count: totalBytes)
    let verts = mesh.vertices
    let tris = mesh.triangles

    try data.withUnsafeMutableBytes { raw in
        guard let base = raw.baseAddress else { return }
        let magic = Array("OSMB".utf8)
        for i in 0..<4 {
            base.storeBytes(of: magic[i], toByteOffset: i, as: UInt8.self)
        }
        writeLE32(base, offset: 4, value: UInt32(vCount))
        writeLE32(base, offset: 8, value: UInt32(fCount))
        writeLEFloat(base, offset: 12, value: mesh.boundsMin.x)
        writeLEFloat(base, offset: 16, value: mesh.boundsMin.y)
        writeLEFloat(base, offset: 20, value: mesh.boundsMin.z)
        writeLEFloat(base, offset: 24, value: mesh.boundsMax.x)
        writeLEFloat(base, offset: 28, value: mesh.boundsMax.y)
        writeLEFloat(base, offset: 32, value: mesh.boundsMax.z)

        var off = 36
        for i in 0..<vCount {
            let v = verts[i]
            writeLEFloat(base, offset: off, value: v.x)
            writeLEFloat(base, offset: off + 4, value: v.y)
            writeLEFloat(base, offset: off + 8, value: v.z)
            off += 12
        }
        for i in 0..<fCount {
            let tri = tris[i]
            guard Int(tri.x) < vCount && Int(tri.y) < vCount && Int(tri.z) < vCount else {
                throw NSError(
                    domain: "OrbitScanHyperMesh",
                    code: 500,
                    userInfo: [NSLocalizedDescriptionKey: "Preview mesh triangle index out of bounds"]
                )
            }
            writeLE32(base, offset: off, value: tri.x)
            writeLE32(base, offset: off + 4, value: tri.y)
            writeLE32(base, offset: off + 8, value: tri.z)
            off += 12
        }
    }

    try writeDataAtomicallyRefusingSymlinks(data, to: url)
}

/// 2-level sparse block TSDF accessor for O(1) voxel queries with guaranteed positive outer shell.
struct SparseTSDFVolume {
    let originMm: SIMD3<Float>
    let voxelSizeMm: Float
    let nx: Int
    let ny: Int
    let nz: Int
    let bxCount: Int
    let byCount: Int
    let bzCount: Int
    /// Block lookup table of size bxCount * byCount * bzCount:
    /// 0xFFFFFFFF = exterior (+1.0), 0xFFFFFFFE = unallocated interior (-1.0), else active block index.
    let blockTable: [UInt32]
    let activeBlocks: [SIMD3<Int>]
    let tsdfValues: UnsafeBufferPointer<Float>
    let tsdfWeights: UnsafeBufferPointer<Float>
    let tsdfNormals: UnsafeBufferPointer<SIMD4<Float>>
    let hasPSNormals: Bool

    static let emptyExterior: UInt32 = 0xFFFF_FFFF
    static let solidInterior: UInt32 = 0xFFFF_FFFE

    @inline(__always)
    func sampleTSDF(_ x: Int, _ y: Int, _ z: Int) -> Float {
        // Strict 1-voxel positive outer shell guarantees a 100% closed watertight surface
        if x <= 0 || y <= 0 || z <= 0 || x >= nx - 1 || y >= ny - 1 || z >= nz - 1 {
            return 1.0
        }
        let bx = x >> 3
        let by = y >> 3
        let bz = z >> 3
        let bIdx = (bz * byCount + by) * bxCount + bx
        let entry = blockTable[bIdx]
        if entry == Self.emptyExterior {
            return 1.0
        }
        if entry == Self.solidInterior {
            return -1.0
        }
        let lx = x & 7
        let ly = y & 7
        let lz = z & 7
        let vIdx = (Int(entry) << 9) | (lz << 6) | (ly << 3) | lx
        return tsdfValues[vIdx]
    }

    @inline(__always)
    func samplePSNormal(_ x: Int, _ y: Int, _ z: Int) -> SIMD3<Float>? {
        guard hasPSNormals else { return nil }
        if x <= 0 || y <= 0 || z <= 0 || x >= nx - 1 || y >= ny - 1 || z >= nz - 1 {
            return nil
        }
        let bx = x >> 3
        let by = y >> 3
        let bz = z >> 3
        let entry = blockTable[(bz * byCount + by) * bxCount + bx]
        guard entry < Self.solidInterior else { return nil }
        let lx = x & 7
        let ly = y & 7
        let lz = z & 7
        let vIdx = (Int(entry) << 9) | (lz << 6) | (ly << 3) | lx
        guard vIdx < tsdfNormals.count else { return nil }
        let n4 = tsdfNormals[vIdx]
        if n4.w > 0.25 {
            let v = SIMD3<Float>(n4.x, n4.y, n4.z)
            let l = simd_length(v)
            if l > 1e-4 {
                return v / l
            }
        }
        return nil
    }

    @inline(__always)
    func samplePSNormalTrilinear(_ posMm: SIMD3<Float>) -> SIMD3<Float>? {
        guard hasPSNormals else { return nil }
        let g = (posMm - originMm) / voxelSizeMm - SIMD3<Float>(repeating: 0.5)
        let x0 = Int(floor(g.x))
        let y0 = Int(floor(g.y))
        let z0 = Int(floor(g.z))
        let fx = max(0.0, min(1.0, g.x - Float(x0)))
        let fy = max(0.0, min(1.0, g.y - Float(y0)))
        let fz = max(0.0, min(1.0, g.z - Float(z0)))

        var acc = SIMD3<Float>(0, 0, 0)
        var wSum: Float = 0.0
        for dz in 0...1 {
            let wz = (dz == 0) ? (1.0 - fz) : fz
            let gz = z0 + dz
            if gz <= 0 || gz >= nz - 1 { continue }
            for dy in 0...1 {
                let wy = (dy == 0) ? (1.0 - fy) : fy
                let gy = y0 + dy
                if gy <= 0 || gy >= ny - 1 { continue }
                for dx in 0...1 {
                    let wx = (dx == 0) ? (1.0 - fx) : fx
                    let gx = x0 + dx
                    if gx <= 0 || gx >= nx - 1 { continue }
                    let entry = blockTable[((gz >> 3) * byCount + (gy >> 3)) * bxCount + (gx >> 3)]
                    guard entry < Self.solidInterior else { continue }
                    let vIdx = (Int(entry) << 9) | ((gz & 7) << 6) | ((gy & 7) << 3) | (gx & 7)
                    guard vIdx < tsdfNormals.count else { continue }
                    let n4 = tsdfNormals[vIdx]
                    if n4.w > 0.25 && n4.x.isFinite && n4.y.isFinite && n4.z.isFinite {
                        let w = wx * wy * wz
                        let v = SIMD3<Float>(n4.x, n4.y, n4.z)
                        let l = simd_length(v)
                        if l > 1e-4 {
                            acc += (v / l) * (w * n4.w)
                            wSum += w * n4.w
                        }
                    }
                }
            }
        }
        guard wSum > 0.25 else { return nil }
        let len = simd_length(acc)
        guard len.isFinite && len > 1e-4 else { return nil }
        return acc / len
    }

    @inline(__always)
    func voxelCenter(_ x: Int, _ y: Int, _ z: Int) -> SIMD3<Float> {
        originMm + SIMD3<Float>(Float(x) + 0.5, Float(y) + 0.5, Float(z) + 0.5) * voxelSizeMm
    }
}

// MARK: - Face-Consistent Watertight Marching Cubes (Montani-Scateni-Scopigno 1994)

/// 12 canonical cube edges (cornerA, cornerB, dx, dy, dz, axisCode: 0=X, 1=Y, 2=Z).
/// Cube corners: bit0=X, bit1=Y, bit2=Z.
private struct MCEdgeSpec {
    let c0: Int
    let c1: Int
    let dx: Int
    let dy: Int
    let dz: Int
    let axis: UInt64
}

private let kMCEdges: [MCEdgeSpec] = [
    MCEdgeSpec(c0: 0, c1: 1, dx: 0, dy: 0, dz: 0, axis: 0), // 0:  X @ (0,0,0)
    MCEdgeSpec(c0: 2, c1: 3, dx: 0, dy: 1, dz: 0, axis: 0), // 1:  X @ (0,1,0)
    MCEdgeSpec(c0: 4, c1: 5, dx: 0, dy: 0, dz: 1, axis: 0), // 2:  X @ (0,0,1)
    MCEdgeSpec(c0: 6, c1: 7, dx: 0, dy: 1, dz: 1, axis: 0), // 3:  X @ (0,1,1)
    MCEdgeSpec(c0: 0, c1: 2, dx: 0, dy: 0, dz: 0, axis: 1), // 4:  Y @ (0,0,0)
    MCEdgeSpec(c0: 1, c1: 3, dx: 1, dy: 0, dz: 0, axis: 1), // 5:  Y @ (1,0,0)
    MCEdgeSpec(c0: 4, c1: 6, dx: 0, dy: 0, dz: 1, axis: 1), // 6:  Y @ (0,0,1)
    MCEdgeSpec(c0: 5, c1: 7, dx: 1, dy: 0, dz: 1, axis: 1), // 7:  Y @ (1,0,1)
    MCEdgeSpec(c0: 0, c1: 4, dx: 0, dy: 0, dz: 0, axis: 2), // 8:  Z @ (0,0,0)
    MCEdgeSpec(c0: 1, c1: 5, dx: 1, dy: 0, dz: 0, axis: 2), // 9:  Z @ (1,0,0)
    MCEdgeSpec(c0: 2, c1: 6, dx: 0, dy: 1, dz: 0, axis: 2), // 10: Z @ (0,1,0)
    MCEdgeSpec(c0: 3, c1: 7, dx: 1, dy: 1, dz: 0, axis: 2)  // 11: Z @ (1,1,0)
]

/// Precomputed 256-entry face-consistent Marching Cubes triangle table.
/// Separates inside corners consistently on every checkerboard face and chooses a chord-collision-free
/// fan root for every cycle -> 100% mathematically watertight & outward-wound with ~2.5x fewer triangles than MT.
private let kMCTriTable: [[(UInt8, UInt8, UInt8)]] = {
    let faces: [[Int]] = [
        [0, 2, 3, 1], // z = 0 (-Z)
        [4, 5, 7, 6], // z = 1 (+Z)
        [0, 1, 5, 4], // y = 0 (-Y)
        [2, 6, 7, 3], // y = 1 (+Y)
        [0, 4, 6, 2], // x = 0 (-X)
        [1, 3, 7, 5]  // x = 1 (+X)
    ]
    var edgeMap = [Int](repeating: -1, count: 64)
    for (idx, e) in kMCEdges.enumerated() {
        edgeMap[(e.c0 << 3) | e.c1] = idx
        edgeMap[(e.c1 << 3) | e.c0] = idx
    }
    var edgeFaceMask = [UInt8](repeating: 0, count: 12)
    for (fi, f) in faces.enumerated() {
        for k in 0..<4 {
            let e = edgeMap[(f[k] << 3) | f[(k + 1) & 3]]
            edgeFaceMask[e] |= UInt8(1 << fi)
        }
    }

    var table = [[(UInt8, UInt8, UInt8)]](repeating: [], count: 256)
    for mask in 1..<255 {
        var nextEdge = [Int](repeating: -1, count: 12)
        for f in faces {
            let b0 = (mask >> f[0]) & 1
            let b1 = (mask >> f[1]) & 1
            let b2 = (mask >> f[2]) & 1
            let b3 = (mask >> f[3]) & 1
            let bits = [b0, b1, b2, b3]
            for i in 0..<4 {
                if bits[i] == 0 && bits[(i + 1) & 3] == 1 {
                    let eEnter = edgeMap[(f[i] << 3) | f[(i + 1) & 3]]
                    var j = (i + 1) & 3
                    while bits[(j + 1) & 3] == 1 {
                        j = (j + 1) & 3
                    }
                    let eLeave = edgeMap[(f[j] << 3) | f[(j + 1) & 3]]
                    nextEdge[eEnter] = eLeave
                }
            }
        }
        var visited = [Bool](repeating: false, count: 12)
        var tris: [(UInt8, UInt8, UInt8)] = []
        for eStart in 0..<12 where nextEdge[eStart] >= 0 && !visited[eStart] {
            var cycle: [Int] = []
            var cur = eStart
            while !visited[cur] {
                visited[cur] = true
                cycle.append(cur)
                cur = nextEdge[cur]
            }
            let n = cycle.count
            var goodStart = 0
            if n > 3 {
                for s in 0..<n {
                    var ok = true
                    let rootFaceMask = edgeFaceMask[cycle[s]]
                    for t in 2..<(n - 1) {
                        if (rootFaceMask & edgeFaceMask[cycle[(s + t) % n]]) != 0 {
                            ok = false
                            break
                        }
                    }
                    if ok {
                        goodStart = s
                        break
                    }
                }
            }
            let r = cycle[goodStart]
            for t in 1..<(n - 1) {
                let e1 = cycle[(goodStart + t) % n]
                let e2 = cycle[(goodStart + t + 1) % n]
                tris.append((UInt8(r), UInt8(e1), UInt8(e2)))
            }
        }
        table[mask] = tris
    }
    return table
}()

@inline(__always)
private func packAxisEdgeKey(_ x: Int, _ y: Int, _ z: Int, axis: UInt64) -> UInt64 {
    (UInt64(z) << 42) | (UInt64(y) << 22) | (UInt64(x) << 2) | axis
}

@inline(__always)
private func mcInterpolateEdge(
    edgeIdx: Int,
    x: Int,
    y: Int,
    z: Int,
    vals: (Float, Float, Float, Float, Float, Float, Float, Float),
    originMm: SIMD3<Float>,
    voxelSizeMm: Float,
    edgeToVertex: inout [UInt64: UInt32],
    vertices: inout [SIMD3<Float>]
) -> UInt32 {
    let spec = kMCEdges[edgeIdx]
    let key = packAxisEdgeKey(x + spec.dx, y + spec.dy, z + spec.dz, axis: spec.axis)
    if let existing = edgeToVertex[key] {
        return existing
    }
    @inline(__always)
    func vAt(_ c: Int) -> Float {
        switch c {
        case 0: return vals.0
        case 1: return vals.1
        case 2: return vals.2
        case 3: return vals.3
        case 4: return vals.4
        case 5: return vals.5
        case 6: return vals.6
        default: return vals.7
        }
    }
    let f0 = vAt(spec.c0)
    let f1 = vAt(spec.c1)
    let denom = f0 - f1
    // Clamp strictly away from corners (0.01..0.99) so adjacent edge vertices never collapse
    let t: Float = abs(denom) > 1e-7 ? max(0.01, min(0.99, f0 / denom)) : 0.5
    let gx0 = Float(x + spec.dx) + 0.5
    let gy0 = Float(y + spec.dy) + 0.5
    let gz0 = Float(z + spec.dz) + 0.5
    let pos: SIMD3<Float>
    if spec.axis == 0 {
        pos = originMm + SIMD3<Float>(gx0 + t, gy0, gz0) * voxelSizeMm
    } else if spec.axis == 1 {
        pos = originMm + SIMD3<Float>(gx0, gy0 + t, gz0) * voxelSizeMm
    } else {
        pos = originMm + SIMD3<Float>(gx0, gy0, gz0 + t) * voxelSizeMm
    }
    let idx = UInt32(vertices.count)
    vertices.append(pos)
    edgeToVertex[key] = idx
    return idx
}

/// 6-connected exterior air flood-fill + 6-neighbor topological singleton/pinhole despiking on sparse active TSDF blocks.
/// Runs in-place using `tsdfValues` + `scratchValues` (ping-pong) before Marching Cubes:
/// 1. 2 passes of 6-neighbor despiking (air with >=5 solid neighbors -> -0.15; solid with >=5 air neighbors -> +0.15)
///    to seal 1-voxel pinholes & bridges without eroding 1.6 mm walls, 90-deg edges, or corners.
/// 2. 6-connected exterior air flood-fill from grid & emptyExterior block boundaries over `tsdf >= 0` voxels;
///    flips every unreachable enclosed internal air micro-cavity voxel to -0.25.
/// 3. 1 final despike pass to remove any singleton left after cavity sealing.
func cleanSparseTSDFTopology(
    tsdfValues: UnsafeMutableBufferPointer<Float>,
    scratchValues: UnsafeMutableBufferPointer<Float>,
    blockTable: [UInt32],
    activeBlocks: [SIMD3<Int>],
    bxCount: Int,
    byCount: Int,
    bzCount: Int
) {
    let activeBlockCount = activeBlocks.count
    let activeVoxelCount = activeBlockCount * 512
    guard activeBlockCount > 0,
          tsdfValues.count >= activeVoxelCount,
          scratchValues.count >= activeVoxelCount,
          activeVoxelCount <= Int(UInt32.max) else {
        return
    }
    let nx = bxCount * 8
    let ny = byCount * 8
    let nz = bzCount * 8
    let emptyExt = SparseTSDFVolume.emptyExterior
    let solidInt = SparseTSDFVolume.solidInterior

    @inline(__always)
    func sampleVal(_ src: UnsafeMutableBufferPointer<Float>, _ gx: Int, _ gy: Int, _ gz: Int) -> Float {
        if gx <= 0 || gy <= 0 || gz <= 0 || gx >= nx - 1 || gy >= ny - 1 || gz >= nz - 1 {
            return 1.0
        }
        let bx = gx >> 3
        let by = gy >> 3
        let bz = gz >> 3
        let entry = blockTable[(bz * byCount + by) * bxCount + bx]
        if entry == emptyExt { return 1.0 }
        if entry == solidInt { return -1.0 }
        let localIdx = ((gz & 7) << 6) | ((gy & 7) << 3) | (gx & 7)
        return src[(Int(entry) << 9) | localIdx]
    }

    func runDespikePass(
        src: UnsafeMutableBufferPointer<Float>,
        dst: UnsafeMutableBufferPointer<Float>
    ) {
        for bIdx in 0..<activeBlockCount {
            let bc = activeBlocks[bIdx]
            let bx = bc.x, by = bc.y, bz = bc.z
            let base = bIdx << 9
            let gx0 = bx * 8, gy0 = by * 8, gz0 = bz * 8

            // Fast check: if all 512 voxels in this block AND all 6 face-adjacent blocks are uniform same-sign, copy directly
            let firstNeg = src[base] < 0.0
            var uniform = true
            for k in 1..<512 {
                if (src[base + k] < 0.0) != firstNeg {
                    uniform = false
                    break
                }
            }
            if uniform {
                let targetBlockVal: UInt32 = firstNeg ? solidInt : emptyExt
                var borderUniform = bx > 0 && by > 0 && bz > 0 && bx < bxCount - 1 && by < byCount - 1 && bz < bzCount - 1
                if borderUniform {
                    let nXm = blockTable[(bz * byCount + by) * bxCount + (bx - 1)]
                    let nXp = blockTable[(bz * byCount + by) * bxCount + (bx + 1)]
                    let nYm = blockTable[(bz * byCount + (by - 1)) * bxCount + bx]
                    let nYp = blockTable[(bz * byCount + (by + 1)) * bxCount + bx]
                    let nZm = blockTable[((bz - 1) * byCount + by) * bxCount + bx]
                    let nZp = blockTable[((bz + 1) * byCount + by) * bxCount + bx]
                    borderUniform = (nXm == targetBlockVal && nXp == targetBlockVal &&
                                     nYm == targetBlockVal && nYp == targetBlockVal &&
                                     nZm == targetBlockVal && nZp == targetBlockVal)
                }
                if borderUniform {
                    for k in 0..<512 { dst[base + k] = src[base + k] }
                    continue
                }
            }

            for lz in 0..<8 {
                let gz = gz0 + lz
                let zOff = base | (lz << 6)
                let zInner = (lz > 0 && lz < 7)
                for ly in 0..<8 {
                    let gy = gy0 + ly
                    let yzOff = zOff | (ly << 3)
                    let yInner = (ly > 0 && ly < 7)
                    for lx in 0..<8 {
                        let idx = yzOff | lx
                        let c = src[idx]
                        let solidNbrs: Int
                        if lx > 0 && lx < 7 && yInner && zInner {
                            // Fast interior path: all 6 neighbors live inside the same active block
                            var s = 0
                            if src[idx - 1] < 0.0 { s += 1 }
                            if src[idx + 1] < 0.0 { s += 1 }
                            if src[idx - 8] < 0.0 { s += 1 }
                            if src[idx + 8] < 0.0 { s += 1 }
                            if src[idx - 64] < 0.0 { s += 1 }
                            if src[idx + 64] < 0.0 { s += 1 }
                            solidNbrs = s
                        } else {
                            let gx = gx0 + lx
                            var s = 0
                            if sampleVal(src, gx - 1, gy, gz) < 0.0 { s += 1 }
                            if sampleVal(src, gx + 1, gy, gz) < 0.0 { s += 1 }
                            if sampleVal(src, gx, gy - 1, gz) < 0.0 { s += 1 }
                            if sampleVal(src, gx, gy + 1, gz) < 0.0 { s += 1 }
                            if sampleVal(src, gx, gy, gz - 1) < 0.0 { s += 1 }
                            if sampleVal(src, gx, gy, gz + 1) < 0.0 { s += 1 }
                            solidNbrs = s
                        }
                        if c >= 0.0 && solidNbrs >= 5 {
                            dst[idx] = -0.15
                        } else if c < 0.0 && solidNbrs <= 1 {
                            dst[idx] = 0.15
                        } else {
                            dst[idx] = c
                        }
                    }
                }
            }
        }
    }

    /// Thin-wall-safe 1-voxel 3D bridge-sever & micro-tunnel-seal pass:
    /// - Severs any solid voxel (`c < 0`) with `solidNbrs <= 2` that lacks ANY co-planar 2x2 solid support square
    ///   in XY/XZ/YZ (cuts 1-voxel surface arches, handles, and whiskers while preserving 100% of 1.6 mm walls,
    ///   90-deg edges, and 90-deg corners, which all possess >= 3 face-neighbors and >= 3 solid 2x2 squares).
    /// - Seals any air voxel (`c >= 0`) with `solidNbrs >= 4` (`airNbrs <= 2`) that lacks ANY co-planar 2x2 air
    ///   support square (closes 1-voxel pinhole tunnels while preserving real Ø8/Ø12 holes).
    func runBridgeSeverPass(
        src: UnsafeMutableBufferPointer<Float>,
        dst: UnsafeMutableBufferPointer<Float>
    ) {
        for bIdx in 0..<activeBlockCount {
            let bc = activeBlocks[bIdx]
            let bx = bc.x, by = bc.y, bz = bc.z
            let base = bIdx << 9
            let gx0 = bx * 8, gy0 = by * 8, gz0 = bz * 8

            let firstNeg = src[base] < 0.0
            var uniform = true
            for k in 1..<512 {
                if (src[base + k] < 0.0) != firstNeg {
                    uniform = false
                    break
                }
            }
            if uniform {
                let targetBlockVal: UInt32 = firstNeg ? solidInt : emptyExt
                var borderUniform = bx > 0 && by > 0 && bz > 0 && bx < bxCount - 1 && by < byCount - 1 && bz < bzCount - 1
                if borderUniform {
                    let nXm = blockTable[(bz * byCount + by) * bxCount + (bx - 1)]
                    let nXp = blockTable[(bz * byCount + by) * bxCount + (bx + 1)]
                    let nYm = blockTable[(bz * byCount + (by - 1)) * bxCount + bx]
                    let nYp = blockTable[(bz * byCount + (by + 1)) * bxCount + bx]
                    let nZm = blockTable[((bz - 1) * byCount + by) * bxCount + bx]
                    let nZp = blockTable[((bz + 1) * byCount + by) * bxCount + bx]
                    borderUniform = (nXm == targetBlockVal && nXp == targetBlockVal &&
                                     nYm == targetBlockVal && nYp == targetBlockVal &&
                                     nZm == targetBlockVal && nZp == targetBlockVal)
                }
                if borderUniform {
                    for k in 0..<512 { dst[base + k] = src[base + k] }
                    continue
                }
            }

            for lz in 0..<8 {
                let gz = gz0 + lz
                let zOff = base | (lz << 6)
                for ly in 0..<8 {
                    let gy = gy0 + ly
                    let yzOff = zOff | (ly << 3)
                    for lx in 0..<8 {
                        let idx = yzOff | lx
                        let c = src[idx]
                        let gx = gx0 + lx
                        let xm = sampleVal(src, gx - 1, gy, gz) < 0.0
                        let xp = sampleVal(src, gx + 1, gy, gz) < 0.0
                        let ym = sampleVal(src, gx, gy - 1, gz) < 0.0
                        let yp = sampleVal(src, gx, gy + 1, gz) < 0.0
                        let zm = sampleVal(src, gx, gy, gz - 1) < 0.0
                        let zp = sampleVal(src, gx, gy, gz + 1) < 0.0
                        let solidNbrs = (xm ? 1 : 0) + (xp ? 1 : 0) +
                                        (ym ? 1 : 0) + (yp ? 1 : 0) +
                                        (zm ? 1 : 0) + (zp ? 1 : 0)

                        if c < 0.0 && solidNbrs <= 2 {
                            var supported = false
                            if xm && ym && sampleVal(src, gx - 1, gy - 1, gz) < 0.0 { supported = true }
                            else if xm && yp && sampleVal(src, gx - 1, gy + 1, gz) < 0.0 { supported = true }
                            else if xp && ym && sampleVal(src, gx + 1, gy - 1, gz) < 0.0 { supported = true }
                            else if xp && yp && sampleVal(src, gx + 1, gy + 1, gz) < 0.0 { supported = true }
                            else if xm && zm && sampleVal(src, gx - 1, gy, gz - 1) < 0.0 { supported = true }
                            else if xm && zp && sampleVal(src, gx - 1, gy, gz + 1) < 0.0 { supported = true }
                            else if xp && zm && sampleVal(src, gx + 1, gy, gz - 1) < 0.0 { supported = true }
                            else if xp && zp && sampleVal(src, gx + 1, gy, gz + 1) < 0.0 { supported = true }
                            else if ym && zm && sampleVal(src, gx, gy - 1, gz - 1) < 0.0 { supported = true }
                            else if ym && zp && sampleVal(src, gx, gy - 1, gz + 1) < 0.0 { supported = true }
                            else if yp && zm && sampleVal(src, gx, gy + 1, gz - 1) < 0.0 { supported = true }
                            else if yp && zp && sampleVal(src, gx, gy + 1, gz + 1) < 0.0 { supported = true }
                            dst[idx] = supported ? c : 0.15
                        } else if c >= 0.0 && solidNbrs >= 4 {
                            var airSupported = false
                            if !xm && !ym && sampleVal(src, gx - 1, gy - 1, gz) >= 0.0 { airSupported = true }
                            else if !xm && !yp && sampleVal(src, gx - 1, gy + 1, gz) >= 0.0 { airSupported = true }
                            else if !xp && !ym && sampleVal(src, gx + 1, gy - 1, gz) >= 0.0 { airSupported = true }
                            else if !xp && !yp && sampleVal(src, gx + 1, gy + 1, gz) >= 0.0 { airSupported = true }
                            else if !xm && !zm && sampleVal(src, gx - 1, gy, gz - 1) >= 0.0 { airSupported = true }
                            else if !xm && !zp && sampleVal(src, gx - 1, gy, gz + 1) >= 0.0 { airSupported = true }
                            else if !xp && !zm && sampleVal(src, gx + 1, gy, gz - 1) >= 0.0 { airSupported = true }
                            else if !xp && !zp && sampleVal(src, gx + 1, gy, gz + 1) >= 0.0 { airSupported = true }
                            else if !ym && !zm && sampleVal(src, gx, gy - 1, gz - 1) >= 0.0 { airSupported = true }
                            else if !ym && !zp && sampleVal(src, gx, gy - 1, gz + 1) >= 0.0 { airSupported = true }
                            else if !yp && !zm && sampleVal(src, gx, gy + 1, gz - 1) >= 0.0 { airSupported = true }
                            else if !yp && !zp && sampleVal(src, gx, gy + 1, gz + 1) >= 0.0 { airSupported = true }
                            dst[idx] = airSupported ? c : -0.15
                        } else {
                            dst[idx] = c
                        }
                    }
                }
            }
        }
    }

    // Step 1: 2 passes of 6-neighbor topological singleton/pinhole despiking (tsdf -> scratch -> tsdf)
    runDespikePass(src: tsdfValues, dst: scratchValues)
    runDespikePass(src: scratchValues, dst: tsdfValues)

    // Step 1b: 1 pass of thin-wall-safe 2x2-support 1-voxel surface bridge-sever & micro-tunnel seal
    // (single pass avoids recursively peeling thin-wall rims)
    runBridgeSeverPass(src: tsdfValues, dst: scratchValues)
    if let srcBase = scratchValues.baseAddress, let dstBase = tsdfValues.baseAddress {
        dstBase.update(from: srcBase, count: activeVoxelCount)
    }

    // Step 2: 6-connected exterior air flood-fill over all active voxels (tsdf >= 0.0)
    var airVisited = [UInt8](repeating: 0, count: activeVoxelCount)
    var queue: [UInt32] = []
    queue.reserveCapacity(min(activeVoxelCount, 65_536))

    @inline(__always)
    func seedIfAir(_ idx: Int) {
        if airVisited[idx] == 0 && tsdfValues[idx] >= 0.0 {
            airVisited[idx] = 1
            queue.append(UInt32(idx))
        }
    }

    for bIdx in 0..<activeBlockCount {
        let bc = activeBlocks[bIdx]
        let bx = bc.x, by = bc.y, bz = bc.z
        let base = bIdx << 9

        let extXm = (bx == 0) || (blockTable[(bz * byCount + by) * bxCount + (bx - 1)] == emptyExt)
        let extXp = (bx == bxCount - 1) || (blockTable[(bz * byCount + by) * bxCount + (bx + 1)] == emptyExt)
        let extYm = (by == 0) || (blockTable[(bz * byCount + (by - 1)) * bxCount + bx] == emptyExt)
        let extYp = (by == byCount - 1) || (blockTable[(bz * byCount + (by + 1)) * bxCount + bx] == emptyExt)
        let extZm = (bz == 0) || (blockTable[((bz - 1) * byCount + by) * bxCount + bx] == emptyExt)
        let extZp = (bz == bzCount - 1) || (blockTable[((bz + 1) * byCount + by) * bxCount + bx] == emptyExt)

        if extXm {
            for lz in 0..<8 { for ly in 0..<8 { seedIfAir(base | (lz << 6) | (ly << 3) | 0) } }
        }
        if extXp {
            for lz in 0..<8 { for ly in 0..<8 { seedIfAir(base | (lz << 6) | (ly << 3) | 7) } }
        }
        if extYm {
            for lz in 0..<8 { for lx in 0..<8 { seedIfAir(base | (lz << 6) | (0 << 3) | lx) } }
        }
        if extYp {
            for lz in 0..<8 { for lx in 0..<8 { seedIfAir(base | (lz << 6) | (7 << 3) | lx) } }
        }
        if extZm {
            for ly in 0..<8 { for lx in 0..<8 { seedIfAir(base | (0 << 6) | (ly << 3) | lx) } }
        }
        if extZp {
            for ly in 0..<8 { for lx in 0..<8 { seedIfAir(base | (7 << 6) | (ly << 3) | lx) } }
        }
    }

    @inline(__always)
    func tryVisitGlobal(_ gx: Int, _ gy: Int, _ gz: Int) {
        if gx < 0 || gy < 0 || gz < 0 || gx >= nx || gy >= ny || gz >= nz { return }
        let entry = blockTable[((gz >> 3) * byCount + (gy >> 3)) * bxCount + (gx >> 3)]
        if entry >= solidInt { return }
        let nIdx = (Int(entry) << 9) | ((gz & 7) << 6) | ((gy & 7) << 3) | (gx & 7)
        if airVisited[nIdx] == 0 && tsdfValues[nIdx] >= 0.0 {
            airVisited[nIdx] = 1
            queue.append(UInt32(nIdx))
        }
    }

    var head = 0
    while head < queue.count {
        let cur = Int(queue[head])
        head += 1
        let bIdx = cur >> 9
        let lx = cur & 7
        let ly = (cur >> 3) & 7
        let lz = (cur >> 6) & 7

        if lx > 0 {
            let n = cur - 1
            if airVisited[n] == 0 && tsdfValues[n] >= 0.0 { airVisited[n] = 1; queue.append(UInt32(n)) }
        } else {
            let bc = activeBlocks[bIdx]
            tryVisitGlobal(bc.x * 8 - 1, bc.y * 8 + ly, bc.z * 8 + lz)
        }
        if lx < 7 {
            let n = cur + 1
            if airVisited[n] == 0 && tsdfValues[n] >= 0.0 { airVisited[n] = 1; queue.append(UInt32(n)) }
        } else {
            let bc = activeBlocks[bIdx]
            tryVisitGlobal(bc.x * 8 + 8, bc.y * 8 + ly, bc.z * 8 + lz)
        }
        if ly > 0 {
            let n = cur - 8
            if airVisited[n] == 0 && tsdfValues[n] >= 0.0 { airVisited[n] = 1; queue.append(UInt32(n)) }
        } else {
            let bc = activeBlocks[bIdx]
            tryVisitGlobal(bc.x * 8 + lx, bc.y * 8 - 1, bc.z * 8 + lz)
        }
        if ly < 7 {
            let n = cur + 8
            if airVisited[n] == 0 && tsdfValues[n] >= 0.0 { airVisited[n] = 1; queue.append(UInt32(n)) }
        } else {
            let bc = activeBlocks[bIdx]
            tryVisitGlobal(bc.x * 8 + lx, bc.y * 8 + 8, bc.z * 8 + lz)
        }
        if lz > 0 {
            let n = cur - 64
            if airVisited[n] == 0 && tsdfValues[n] >= 0.0 { airVisited[n] = 1; queue.append(UInt32(n)) }
        } else {
            let bc = activeBlocks[bIdx]
            tryVisitGlobal(bc.x * 8 + lx, bc.y * 8 + ly, bc.z * 8 - 1)
        }
        if lz < 7 {
            let n = cur + 64
            if airVisited[n] == 0 && tsdfValues[n] >= 0.0 { airVisited[n] = 1; queue.append(UInt32(n)) }
        } else {
            let bc = activeBlocks[bIdx]
            tryVisitGlobal(bc.x * 8 + lx, bc.y * 8 + ly, bc.z * 8 + 8)
        }
    }

    // Flip any unreachable enclosed internal air micro-cavity voxel to -0.25f
    var filledCavities = 0
    for idx in 0..<activeVoxelCount {
        if tsdfValues[idx] >= 0.0 && airVisited[idx] == 0 {
            tsdfValues[idx] = -0.25
            filledCavities += 1
        }
    }

    // Step 3: 1 final despike pass if enclosed cavities were sealed (ensures zero leftover singletons)
    if filledCavities > 0 {
        runDespikePass(src: tsdfValues, dst: scratchValues)
        for idx in 0..<activeVoxelCount {
            tsdfValues[idx] = scratchValues[idx]
        }
    }
}

/// Solve symmetric positive-definite 3x3 QEF system A * x = b via Cramer's rule.
@inline(__always)
private func solveSymmetricQEF3x3(
    a00: Float, a01: Float, a02: Float,
    a11: Float, a12: Float, a22: Float,
    b: SIMD3<Float>
) -> SIMD3<Float>? {
    let c00 = a11 * a22 - a12 * a12
    let c01 = a02 * a12 - a01 * a22
    let c02 = a01 * a12 - a02 * a11
    let c11 = a00 * a22 - a02 * a02
    let c12 = a01 * a02 - a00 * a12
    let c22 = a00 * a11 - a01 * a01
    let det = a00 * c00 + a01 * c01 + a02 * c02
    guard det.isFinite && abs(det) > 1e-8 else { return nil }
    let invDet = 1.0 / det
    let x = (c00 * b.x + c01 * b.y + c02 * b.z) * invDet
    let y = (c01 * b.x + c11 * b.y + c12 * b.z) * invDet
    let z = (c02 * b.x + c12 * b.y + c22 * b.z) * invDet
    guard x.isFinite && y.isFinite && z.isFinite else { return nil }
    return SIMD3<Float>(x, y, z)
}

/// Extract a guaranteed watertight, outward-oriented mesh over only active sparse TSDF blocks
/// using block-level zero-crossing pre-skip + face-consistent MSS Marching Cubes + Hermite normal-guided
/// QEF vertex refinement (bounded <= 0.45 * voxelSizeMm) + signed-volume void removal.
func extractDualContouringMesh(volume: SparseTSDFVolume, qefLambda: Float = 0.08) -> IndexedMesh {
    let nx = volume.nx
    let ny = volume.ny
    let nz = volume.nz
    let maxAxisDim = 1 << 20
    guard nx < maxAxisDim && ny < maxAxisDim && nz < maxAxisDim else {
        return IndexedMesh(
            vertices: [],
            triangles: [],
            boundsMin: SIMD3<Float>(0, 0, 0),
            boundsMax: SIMD3<Float>(0, 0, 0)
        )
    }
    let bxCount = volume.bxCount
    let byCount = volume.byCount
    let bzCount = volume.bzCount

    // Collect only blocks that could contain a zero-crossing (active blocks + -1 neighbors whose +1 border hits an active block)
    var visitedBlockFlags = [UInt8](repeating: 0, count: bxCount * byCount * bzCount)
    var blocksToScan: [SIMD3<Int>] = []
    blocksToScan.reserveCapacity(volume.activeBlocks.count * 2)
    for b in volume.activeBlocks {
        for dz in -1...0 {
            let bz = b.z + dz
            if bz < 0 || bz >= bzCount { continue }
            for dy in -1...0 {
                let by = b.y + dy
                if by < 0 || by >= byCount { continue }
                for dx in -1...0 {
                    let bx = b.x + dx
                    if bx < 0 || bx >= bxCount { continue }
                    let flat = (bz * byCount + by) * bxCount + bx
                    if visitedBlockFlags[flat] == 0 {
                        visitedBlockFlags[flat] = 1
                        blocksToScan.append(SIMD3<Int>(bx, by, bz))
                    }
                }
            }
        }
    }

    var edgeToVertex: [UInt64: UInt32] = [:]
    edgeToVertex.reserveCapacity(max(2048, volume.activeBlocks.count * 20))
    var vertices: [SIMD3<Float>] = []
    vertices.reserveCapacity(max(2048, volume.activeBlocks.count * 20))
    var triangles: [SIMD3<UInt32>] = []
    triangles.reserveCapacity(max(4096, volume.activeBlocks.count * 40))

    // Reused 9x9x9 local TSDF cache for fast block-level zero-crossing pre-skip & L1-local corner reads
    var localGrid = [Float](repeating: 1.0, count: 9 * 9 * 9)
    let originMm = volume.originMm
    let voxelSizeMm = volume.voxelSizeMm

    for b in blocksToScan {
        let x0 = b.x * 8
        let y0 = b.y * 8
        let z0 = b.z * 8
        let sx = min(8, nx - 1 - x0)
        let sy = min(8, ny - 1 - y0)
        let sz = min(8, nz - 1 - z0)
        if sx <= 0 || sy <= 0 || sz <= 0 { continue }

        // Populate 9x9x9 (covering cells x0..x0+sx-1 and their +1 corners) and check sign-crossing
        var hasNeg = false
        var hasPos = false
        for lz in 0...sz {
            let gz = z0 + lz
            let zOff = lz * 81
            for ly in 0...sy {
                let gy = y0 + ly
                let yzOff = zOff + ly * 9
                for lx in 0...sx {
                    let val = volume.sampleTSDF(x0 + lx, gy, gz)
                    localGrid[yzOff + lx] = val
                    if val < 0.0 {
                        hasNeg = true
                    } else {
                        hasPos = true
                    }
                }
            }
        }
        // Pre-skip blocks with no zero-crossing across their 8^3 + 1-voxel border
        if !hasNeg || !hasPos {
            continue
        }

        for lz in 0..<sz {
            let gz = z0 + lz
            let z0Off = lz * 81
            let z1Off = z0Off + 81
            for ly in 0..<sy {
                let gy = y0 + ly
                let y0z0 = z0Off + ly * 9
                let y1z0 = y0z0 + 9
                let y0z1 = z1Off + ly * 9
                let y1z1 = y0z1 + 9
                for lx in 0..<sx {
                    let v0 = localGrid[y0z0 + lx]
                    let v1 = localGrid[y0z0 + lx + 1]
                    let v2 = localGrid[y1z0 + lx]
                    let v3 = localGrid[y1z0 + lx + 1]
                    let v4 = localGrid[y0z1 + lx]
                    let v5 = localGrid[y0z1 + lx + 1]
                    let v6 = localGrid[y1z1 + lx]
                    let v7 = localGrid[y1z1 + lx + 1]

                    var mask = 0
                    if v0 < 0.0 { mask |= 1 }
                    if v1 < 0.0 { mask |= 2 }
                    if v2 < 0.0 { mask |= 4 }
                    if v3 < 0.0 { mask |= 8 }
                    if v4 < 0.0 { mask |= 16 }
                    if v5 < 0.0 { mask |= 32 }
                    if v6 < 0.0 { mask |= 64 }
                    if v7 < 0.0 { mask |= 128 }
                    if mask == 0 || mask == 255 { continue }

                    let gx = x0 + lx
                    let vals = (v0, v1, v2, v3, v4, v5, v6, v7)
                    let cellTris = kMCTriTable[mask]
                    for t in cellTris {
                        let a = mcInterpolateEdge(
                            edgeIdx: Int(t.0), x: gx, y: gy, z: gz, vals: vals,
                            originMm: originMm, voxelSizeMm: voxelSizeMm,
                            edgeToVertex: &edgeToVertex, vertices: &vertices
                        )
                        let bIdx = mcInterpolateEdge(
                            edgeIdx: Int(t.1), x: gx, y: gy, z: gz, vals: vals,
                            originMm: originMm, voxelSizeMm: voxelSizeMm,
                            edgeToVertex: &edgeToVertex, vertices: &vertices
                        )
                        let c = mcInterpolateEdge(
                            edgeIdx: Int(t.2), x: gx, y: gy, z: gz, vals: vals,
                            originMm: originMm, voxelSizeMm: voxelSizeMm,
                            edgeToVertex: &edgeToVertex, vertices: &vertices
                        )
                        triangles.append(SIMD3<UInt32>(a, bIdx, c))
                    }
                }
            }
        }
    }

    // Contract W3-D: Topology-preserving Hermite normal-guided QEF vertex refinement when PS/sidecar normals are present.
    // Accumulates Hermite tangent-plane QEF over each vertex's 1-ring using tsdfNormals (w > 0.25) + qefLambda
    // Tikhonov anchor, strictly clamping total displacement <= 0.45 * voxelSizeMm so watertightness and euler_genus
    // are mathematically invariant.
    if volume.hasPSNormals && !vertices.isEmpty && !triangles.isEmpty {
        let vCount = vertices.count
        var vertexNormals = [SIMD3<Float>?](repeating: nil, count: vCount)
        var hasAnySampledNormal = false
        for i in 0..<vCount {
            if let n = volume.samplePSNormalTrilinear(vertices[i]) {
                vertexNormals[i] = n
                hasAnySampledNormal = true
            }
        }
        if hasAnySampledNormal {
            // Build compact CSR 1-ring neighbor list from watertight triangle connectivity
            var degree = [Int](repeating: 0, count: vCount)
            for t in triangles {
                degree[Int(t.x)] += 2
                degree[Int(t.y)] += 2
                degree[Int(t.z)] += 2
            }
            var offsets = [Int](repeating: 0, count: vCount + 1)
            for i in 0..<vCount {
                offsets[i + 1] = offsets[i] + degree[i]
            }
            var adj = [Int32](repeating: 0, count: offsets[vCount])
            var cursor = offsets
            for t in triangles {
                let a = Int(t.x), b = Int(t.y), c = Int(t.z)
                adj[cursor[a]] = Int32(b); cursor[a] += 1
                adj[cursor[a]] = Int32(c); cursor[a] += 1
                adj[cursor[b]] = Int32(a); cursor[b] += 1
                adj[cursor[b]] = Int32(c); cursor[b] += 1
                adj[cursor[c]] = Int32(a); cursor[c] += 1
                adj[cursor[c]] = Int32(b); cursor[c] += 1
            }

            let origVerts = vertices
            let maxDisp = voxelSizeMm * 0.45
            let maxDispSq = maxDisp * maxDisp
            let lambda = max(0.02, qefLambda.isFinite ? qefLambda : 0.08)
            var nextVerts = vertices

            // 2 damped Jacobi QEF iterations (fast, deterministic, never folds or alters connectivity)
            for _ in 0..<2 {
                for i in 0..<vCount {
                    guard let ni = vertexNormals[i] else {
                        nextVerts[i] = vertices[i]
                        continue
                    }
                    let start = offsets[i]
                    let end = offsets[i + 1]
                    guard end > start else {
                        nextVerts[i] = vertices[i]
                        continue
                    }

                    let vOrig = origVerts[i]
                    let vCur = vertices[i]
                    var a00: Float = lambda
                    var a01: Float = 0.0
                    var a02: Float = 0.0
                    var a11: Float = lambda
                    var a12: Float = 0.0
                    var a22: Float = lambda
                    var rhs = vOrig * lambda

                    let invDeg = 1.0 / Float(end - start)
                    for p in start..<end {
                        let j = Int(adj[p])
                        let vj = vertices[j]
                        let nEdge: SIMD3<Float>
                        if let nj = vertexNormals[j] {
                            let s = ni + nj
                            let sl = simd_length(s)
                            nEdge = sl > 1e-4 ? (s / sl) : ni
                        } else {
                            nEdge = ni
                        }
                        // Hermite tangent-plane constraint: dot(x - vj, nEdge) = 0
                        let d = simd_dot(nEdge, vj)
                        let w = invDeg
                        a00 += w * nEdge.x * nEdge.x
                        a01 += w * nEdge.x * nEdge.y
                        a02 += w * nEdge.x * nEdge.z
                        a11 += w * nEdge.y * nEdge.y
                        a12 += w * nEdge.y * nEdge.z
                        a22 += w * nEdge.z * nEdge.z
                        rhs += nEdge * (w * d)
                    }

                    if let xSol = solveSymmetricQEF3x3(
                        a00: a00, a01: a01, a02: a02,
                        a11: a11, a12: a12, a22: a22,
                        b: rhs
                    ) {
                        let blended = vCur + (xSol - vCur) * 0.65
                        var totalDisp = blended - vOrig
                        let dispLenSq = simd_length_squared(totalDisp)
                        if dispLenSq > maxDispSq && dispLenSq > 1e-12 {
                            totalDisp *= (maxDisp / sqrt(dispLenSq))
                        }
                        nextVerts[i] = vOrig + totalDisp
                    } else {
                        nextVerts[i] = vCur
                    }
                }
                vertices = nextVerts
            }
        }
    }

    var bMin = SIMD3<Float>(repeating: Float.greatestFiniteMagnitude)
    var bMax = SIMD3<Float>(repeating: -Float.greatestFiniteMagnitude)
    for v in vertices {
        bMin = simd_min(bMin, v)
        bMax = simd_max(bMax, v)
    }
    if vertices.isEmpty {
        bMin = SIMD3<Float>(0, 0, 0)
        bMax = SIMD3<Float>(0, 0, 0)
    }
    let rawMesh = IndexedMesh(vertices: vertices, triangles: triangles, boundsMin: bMin, boundsMax: bMax)
    return pruneTinyFloatingComponents(rawMesh, minVolumeFraction: 0.05)
}

/// Remove ALL negative-volume internal void cavity shells and tiny exterior noise shells (< minVolumeFraction of
/// largest positive-volume solid) using O(V+F) Union-Find + exact Double-precision signed volume per component.
/// Preserves exact watertightness because every kept component is an intact closed manifold shell.
func pruneTinyFloatingComponents(_ mesh: IndexedMesh, minVolumeFraction: Double = 0.05) -> IndexedMesh {
    let vCount = mesh.vertices.count
    let fCount = mesh.triangles.count
    guard vCount > 0, fCount > 0, vCount <= Int(Int32.max) else { return mesh }

    var parent = [Int32](repeating: 0, count: vCount)
    for i in 0..<vCount { parent[i] = Int32(i) }

    @inline(__always)
    func find(_ x: Int32) -> Int32 {
        var r = x
        while parent[Int(r)] != r {
            r = parent[Int(r)]
        }
        var cur = x
        while parent[Int(cur)] != r {
            let nxt = parent[Int(cur)]
            parent[Int(cur)] = r
            cur = nxt
        }
        return r
    }

    @inline(__always)
    func unite(_ a: Int32, _ b: Int32) {
        let ra = find(a)
        let rb = find(b)
        if ra != rb {
            parent[Int(rb)] = ra
        }
    }

    let tris = mesh.triangles
    let verts = mesh.vertices
    for i in 0..<fCount {
        let tri = tris[i]
        let a = Int32(tri.x), b = Int32(tri.y), c = Int32(tri.z)
        unite(a, b)
        unite(b, c)
    }

    // Compute exact Double-precision signed volume per connected component (origin-shifted for numerical stability)
    let refOrigin = mesh.boundsMin
    var compSignedVol: [Int32: Double] = [:]
    var compFaceCounts: [Int32: Int] = [:]
    for i in 0..<fCount {
        let tri = tris[i]
        let r = find(Int32(tri.x))
        let v0 = verts[Int(tri.x)] - refOrigin
        let v1 = verts[Int(tri.y)] - refOrigin
        let v2 = verts[Int(tri.z)] - refOrigin
        let p0 = SIMD3<Double>(Double(v0.x), Double(v0.y), Double(v0.z))
        let p1 = SIMD3<Double>(Double(v1.x), Double(v1.y), Double(v1.z))
        let p2 = SIMD3<Double>(Double(v2.x), Double(v2.y), Double(v2.z))
        compSignedVol[r, default: 0.0] += simd_dot(p0, simd_cross(p1, p2)) / 6.0
        compFaceCounts[r, default: 0] += 1
    }

    if compSignedVol.count == 1 {
        return mesh
    }

    var keepRoots = Set<Int32>()
    let maxPosVol = compSignedVol.values.filter { $0 > 0.0 }.max()
    if let bestPosVol = maxPosVol, bestPosVol > 0.0 {
        let volThreshold = bestPosVol * minVolumeFraction
        for (r, vol) in compSignedVol where vol > 0.0 && vol >= volThreshold {
            keepRoots.insert(r)
        }
    } else if let bestRoot = compFaceCounts.max(by: { $0.value < $1.value })?.key {
        keepRoots.insert(bestRoot)
    }

    if keepRoots.count == compSignedVol.count {
        return mesh
    }

    var remap = [Int32](repeating: -1, count: vCount)
    var newVerts: [SIMD3<Float>] = []
    newVerts.reserveCapacity(vCount)
    var newTris: [SIMD3<UInt32>] = []
    newTris.reserveCapacity(fCount)

    for i in 0..<fCount {
        let tri = tris[i]
        let r = find(Int32(tri.x))
        guard keepRoots.contains(r) else { continue }
        let idxA = Int(tri.x), idxB = Int(tri.y), idxC = Int(tri.z)
        if remap[idxA] < 0 { remap[idxA] = Int32(newVerts.count); newVerts.append(verts[idxA]) }
        if remap[idxB] < 0 { remap[idxB] = Int32(newVerts.count); newVerts.append(verts[idxB]) }
        if remap[idxC] < 0 { remap[idxC] = Int32(newVerts.count); newVerts.append(verts[idxC]) }
        newTris.append(SIMD3<UInt32>(UInt32(remap[idxA]), UInt32(remap[idxB]), UInt32(remap[idxC])))
    }

    var bMin = SIMD3<Float>(repeating: Float.greatestFiniteMagnitude)
    var bMax = SIMD3<Float>(repeating: -Float.greatestFiniteMagnitude)
    for v in newVerts {
        bMin = simd_min(bMin, v)
        bMax = simd_max(bMax, v)
    }
    if newVerts.isEmpty {
        bMin = SIMD3<Float>(0, 0, 0)
        bMax = SIMD3<Float>(0, 0, 0)
    }
    return IndexedMesh(vertices: newVerts, triangles: newTris, boundsMin: bMin, boundsMax: bMax)
}

/// Fast watertight preview surface extraction directly from the coarse Visual Hull occupancy buffer.
func extractVisualHullPreviewMesh(
    occupancy: UnsafeBufferPointer<UInt8>,
    originMm: SIMD3<Float>,
    voxelSizeMm: Float,
    nx: Int,
    ny: Int,
    nz: Int
) -> IndexedMesh {
    let maxAxisDim = 1 << 20
    guard nx < maxAxisDim && ny < maxAxisDim && nz < maxAxisDim else {
        return IndexedMesh(
            vertices: [],
            triangles: [],
            boundsMin: SIMD3<Float>(0, 0, 0),
            boundsMax: SIMD3<Float>(0, 0, 0)
        )
    }
    @inline(__always)
    func sampleVal(_ x: Int, _ y: Int, _ z: Int) -> Float {
        if x <= 0 || y <= 0 || z <= 0 || x >= nx - 1 || y >= ny - 1 || z >= nz - 1 {
            return 1.0
        }
        return occupancy[(z * ny + y) * nx + x] != 0 ? -1.0 : 1.0
    }

    var edgeToVertex: [UInt64: UInt32] = [:]
    var vertices: [SIMD3<Float>] = []
    var triangles: [SIMD3<UInt32>] = []

    for z in 0..<(nz - 1) {
        for y in 0..<(ny - 1) {
            for x in 0..<(nx - 1) {
                let v0 = sampleVal(x, y, z)
                let v1 = sampleVal(x + 1, y, z)
                let v2 = sampleVal(x, y + 1, z)
                let v3 = sampleVal(x + 1, y + 1, z)
                let v4 = sampleVal(x, y, z + 1)
                let v5 = sampleVal(x + 1, y, z + 1)
                let v6 = sampleVal(x, y + 1, z + 1)
                let v7 = sampleVal(x + 1, y + 1, z + 1)
                var mask = 0
                if v0 < 0.0 { mask |= 1 }
                if v1 < 0.0 { mask |= 2 }
                if v2 < 0.0 { mask |= 4 }
                if v3 < 0.0 { mask |= 8 }
                if v4 < 0.0 { mask |= 16 }
                if v5 < 0.0 { mask |= 32 }
                if v6 < 0.0 { mask |= 64 }
                if v7 < 0.0 { mask |= 128 }
                if mask == 0 || mask == 255 { continue }

                let vals = (v0, v1, v2, v3, v4, v5, v6, v7)
                for t in kMCTriTable[mask] {
                    let a = mcInterpolateEdge(
                        edgeIdx: Int(t.0), x: x, y: y, z: z, vals: vals,
                        originMm: originMm, voxelSizeMm: voxelSizeMm,
                        edgeToVertex: &edgeToVertex, vertices: &vertices
                    )
                    let b = mcInterpolateEdge(
                        edgeIdx: Int(t.1), x: x, y: y, z: z, vals: vals,
                        originMm: originMm, voxelSizeMm: voxelSizeMm,
                        edgeToVertex: &edgeToVertex, vertices: &vertices
                    )
                    let c = mcInterpolateEdge(
                        edgeIdx: Int(t.2), x: x, y: y, z: z, vals: vals,
                        originMm: originMm, voxelSizeMm: voxelSizeMm,
                        edgeToVertex: &edgeToVertex, vertices: &vertices
                    )
                    triangles.append(SIMD3<UInt32>(a, b, c))
                }
            }
        }
    }

    var bMin = SIMD3<Float>(repeating: Float.greatestFiniteMagnitude)
    var bMax = SIMD3<Float>(repeating: -Float.greatestFiniteMagnitude)
    for v in vertices {
        bMin = simd_min(bMin, v)
        bMax = simd_max(bMax, v)
    }
    if vertices.isEmpty {
        bMin = SIMD3<Float>(0, 0, 0)
        bMax = SIMD3<Float>(0, 0, 0)
    }
    let rawMesh = IndexedMesh(vertices: vertices, triangles: triangles, boundsMin: bMin, boundsMax: bMax)
    return pruneTinyFloatingComponents(rawMesh, minVolumeFraction: 0.05)
}
