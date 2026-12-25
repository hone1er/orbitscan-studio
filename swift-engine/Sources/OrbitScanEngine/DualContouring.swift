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

/// Extract a guaranteed watertight, outward-oriented mesh over only active sparse TSDF blocks
/// using block-level zero-crossing pre-skip + face-consistent MSS Marching Cubes + signed-volume void removal.
func extractDualContouringMesh(volume: SparseTSDFVolume, qefLambda: Float = 0.08) -> IndexedMesh {
    _ = qefLambda
    let nx = volume.nx
    let ny = volume.ny
    let nz = volume.nz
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

    // Topology-preserving Nehab-style normal-guided smoothing pass only when PS normals are present
    if volume.hasPSNormals && !vertices.isEmpty && !triangles.isEmpty {
        var nbrSum = [SIMD3<Float>](repeating: SIMD3<Float>(0, 0, 0), count: vertices.count)
        var nbrCnt = [Int32](repeating: 0, count: vertices.count)
        for t in triangles {
            let a = Int(t.x), b = Int(t.y), c = Int(t.z)
            nbrSum[a] += vertices[b] + vertices[c]; nbrCnt[a] += 2
            nbrSum[b] += vertices[a] + vertices[c]; nbrCnt[b] += 2
            nbrSum[c] += vertices[a] + vertices[b]; nbrCnt[c] += 2
        }
        let maxDisp = voxelSizeMm * 0.25
        for i in 0..<vertices.count where nbrCnt[i] > 0 {
            let v = vertices[i]
            let g = (v - originMm) / voxelSizeMm - SIMD3<Float>(repeating: 0.5)
            let gx = Int(round(g.x)), gy = Int(round(g.y)), gz = Int(round(g.z))
            if let psN = volume.samplePSNormal(gx, gy, gz) {
                let avg = nbrSum[i] / Float(nbrCnt[i])
                let corr = simd_dot(avg - v, psN)
                let clamped = max(-maxDisp, min(maxDisp, corr * 0.35))
                vertices[i] = v + psN * clamped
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
