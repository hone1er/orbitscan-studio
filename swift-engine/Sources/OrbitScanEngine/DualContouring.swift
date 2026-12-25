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
    var data = Data(capacity: totalBytes)

    var header = [UInt8](repeating: 0, count: 80)
    let title = Array("OrbitScan HyperMesh Metal Engine (mm)".utf8)
    for i in 0..<min(title.count, 80) {
        header[i] = title[i]
    }
    data.append(contentsOf: header)

    var countLE = UInt32(triCount).littleEndian
    withUnsafeBytes(of: &countLE) { data.append(contentsOf: $0) }

    @inline(__always)
    func appendFloat(_ v: Float) {
        var bits = v.bitPattern.littleEndian
        withUnsafeBytes(of: &bits) { data.append(contentsOf: $0) }
    }

    let verts = mesh.vertices
    var attrLE: UInt16 = 0
    for tri in mesh.triangles {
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
        let e1 = v1 - v0
        let e2 = v2 - v0
        let cr = simd_cross(e1, e2)
        let len = simd_length(cr)
        let n = (len > 1e-12) ? (cr / len) : SIMD3<Float>(0, 0, 1)

        appendFloat(n.x); appendFloat(n.y); appendFloat(n.z)
        appendFloat(v0.x); appendFloat(v0.y); appendFloat(v0.z)
        appendFloat(v1.x); appendFloat(v1.y); appendFloat(v1.z)
        appendFloat(v2.x); appendFloat(v2.y); appendFloat(v2.z)
        withUnsafeBytes(of: &attrLE) { data.append(contentsOf: $0) }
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
    var data = Data(capacity: totalBytes)

    data.append(contentsOf: Array("OSMB".utf8))

    @inline(__always)
    func appendU32(_ v: UInt32) {
        var le = v.littleEndian
        withUnsafeBytes(of: &le) { data.append(contentsOf: $0) }
    }
    @inline(__always)
    func appendF32(_ v: Float) {
        var le = v.bitPattern.littleEndian
        withUnsafeBytes(of: &le) { data.append(contentsOf: $0) }
    }

    appendU32(UInt32(vCount))
    appendU32(UInt32(fCount))
    appendF32(mesh.boundsMin.x)
    appendF32(mesh.boundsMin.y)
    appendF32(mesh.boundsMin.z)
    appendF32(mesh.boundsMax.x)
    appendF32(mesh.boundsMax.y)
    appendF32(mesh.boundsMax.z)

    for v in mesh.vertices {
        appendF32(v.x); appendF32(v.y); appendF32(v.z)
    }
    for tri in mesh.triangles {
        guard Int(tri.x) < vCount && Int(tri.y) < vCount && Int(tri.z) < vCount else {
            throw NSError(
                domain: "OrbitScanHyperMesh",
                code: 500,
                userInfo: [NSLocalizedDescriptionKey: "Preview mesh triangle index out of bounds"]
            )
        }
        appendU32(tri.x); appendU32(tri.y); appendU32(tri.z)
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

private struct GridEdgeKey: Hashable {
    let a: UInt64
    let b: UInt64

    @inline(__always)
    init(_ k0: UInt64, _ k1: UInt64) {
        if k0 < k1 {
            self.a = k0
            self.b = k1
        } else {
            self.a = k1
            self.b = k0
        }
    }
}

/// Positively-oriented Kuhn 6-tetrahedra decomposition of a voxel cube (corners 0..7, bit0=X, bit1=Y, bit2=Z).
/// Conformal across all 6 cube faces with zero ambiguous saddle cases -> mathematically 100% watertight & outward-wound.
private let kKuhnTetrahedra: [(Int, Int, Int, Int)] = [
    (0, 1, 3, 7),
    (0, 1, 7, 5),
    (0, 2, 6, 7),
    (0, 2, 7, 3),
    (0, 4, 5, 7),
    (0, 4, 7, 6)
]

private let kCubeCornerOffsets: [(Int, Int, Int)] = [
    (0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0),
    (0, 0, 1), (1, 0, 1), (0, 1, 1), (1, 1, 1)
]

@inline(__always)
private func packNodeKey(_ x: Int, _ y: Int, _ z: Int) -> UInt64 {
    (UInt64(z) << 40) | (UInt64(y) << 20) | UInt64(x)
}

/// Core conformal Marching Tetrahedra emitter for a single positively-oriented tetrahedron (a, b, c, d).
@inline(__always)
private func emitTetrahedron(
    _ ia: Int, _ ib: Int, _ ic: Int, _ id: Int,
    vals: (Float, Float, Float, Float, Float, Float, Float, Float),
    keys: (UInt64, UInt64, UInt64, UInt64, UInt64, UInt64, UInt64, UInt64),
    pts: (SIMD3<Float>, SIMD3<Float>, SIMD3<Float>, SIMD3<Float>, SIMD3<Float>, SIMD3<Float>, SIMD3<Float>, SIMD3<Float>),
    edgeToVertex: inout [GridEdgeKey: UInt32],
    vertices: inout [SIMD3<Float>],
    triangles: inout [SIMD3<UInt32>]
) {
    @inline(__always)
    func vAt(_ i: Int) -> Float {
        switch i {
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
    @inline(__always)
    func kAt(_ i: Int) -> UInt64 {
        switch i {
        case 0: return keys.0
        case 1: return keys.1
        case 2: return keys.2
        case 3: return keys.3
        case 4: return keys.4
        case 5: return keys.5
        case 6: return keys.6
        default: return keys.7
        }
    }
    @inline(__always)
    func pAt(_ i: Int) -> SIMD3<Float> {
        switch i {
        case 0: return pts.0
        case 1: return pts.1
        case 2: return pts.2
        case 3: return pts.3
        case 4: return pts.4
        case 5: return pts.5
        case 6: return pts.6
        default: return pts.7
        }
    }

    let va = vAt(ia), vb = vAt(ib), vc = vAt(ic), vd = vAt(id)
    var code = 0
    if va < 0 { code |= 1 }
    if vb < 0 { code |= 2 }
    if vc < 0 { code |= 4 }
    if vd < 0 { code |= 8 }
    if code == 0 || code == 15 { return }

    @inline(__always)
    func interp(_ i0: Int, _ i1: Int) -> UInt32 {
        let ek = GridEdgeKey(kAt(i0), kAt(i1))
        if let existing = edgeToVertex[ek] {
            return existing
        }
        let f0 = vAt(i0)
        let f1 = vAt(i1)
        let denom = f0 - f1
        // Clamp strictly away from corners (0.01..0.99) so adjacent edge vertices never collapse to identical Float32 coords
        let t: Float = abs(denom) > 1e-7 ? max(0.01, min(0.99, f0 / denom)) : 0.5
        let pos = pAt(i0) + (pAt(i1) - pAt(i0)) * t
        let idx = UInt32(vertices.count)
        vertices.append(pos)
        edgeToVertex[ek] = idx
        return idx
    }

    @inline(__always)
    func tri(_ u: UInt32, _ v: UInt32, _ w: UInt32) {
        triangles.append(SIMD3<UInt32>(u, v, w))
    }
    @inline(__always)
    func quad(_ u0: UInt32, _ u1: UInt32, _ u2: UInt32, _ u3: UInt32) {
        triangles.append(SIMD3<UInt32>(u0, u1, u2))
        triangles.append(SIMD3<UInt32>(u0, u2, u3))
    }

    switch code {
    // 1 vertex inside (outward from inside vertex toward outside 3)
    case 1:  tri(interp(ia, ib), interp(ia, ic), interp(ia, id))
    case 2:  tri(interp(ib, ia), interp(ib, id), interp(ib, ic))
    case 4:  tri(interp(ic, ia), interp(ic, ib), interp(ic, id))
    case 8:  tri(interp(id, ia), interp(id, ic), interp(id, ib))
    // 3 vertices inside (reversed winding of lone outside vertex)
    case 14: tri(interp(ia, ib), interp(ia, id), interp(ia, ic))
    case 13: tri(interp(ib, ia), interp(ib, ic), interp(ib, id))
    case 11: tri(interp(ic, ia), interp(ic, id), interp(ic, ib))
    case 7:  tri(interp(id, ia), interp(id, ib), interp(id, ic))
    // 2 vertices inside (outward quad separating inside pair from outside pair)
    case 3:  quad(interp(ia, ic), interp(ia, id), interp(ib, id), interp(ib, ic))
    case 5:  quad(interp(ia, id), interp(ia, ib), interp(ic, ib), interp(ic, id))
    case 9:  quad(interp(ia, ib), interp(ia, ic), interp(id, ic), interp(id, ib))
    case 6:  quad(interp(ib, ia), interp(ib, id), interp(ic, id), interp(ic, ia))
    case 10: quad(interp(ib, ic), interp(ib, ia), interp(id, ia), interp(id, ic))
    case 12: quad(interp(ic, ia), interp(ic, ib), interp(id, ib), interp(id, ia))
    default: break
    }
}

/// Extract a guaranteed watertight, outward-oriented mesh over only the active sparse TSDF blocks
/// via conformal Kuhn Marching Tetrahedra + optional Photometric-Stereo normal-guided vertex refinement.
func extractDualContouringMesh(volume: SparseTSDFVolume, qefLambda: Float = 0.08) -> IndexedMesh {
    _ = qefLambda
    let nx = volume.nx
    let ny = volume.ny
    let nz = volume.nz

    var visitedBlockFlags = [UInt8](repeating: 0, count: volume.bxCount * volume.byCount * volume.bzCount)
    var blocksToScan: [SIMD3<Int>] = []
    blocksToScan.reserveCapacity(volume.activeBlocks.count * 2)
    for b in volume.activeBlocks {
        for dz in -1...1 {
            for dy in -1...1 {
                for dx in -1...1 {
                    let bx = b.x + dx
                    let by = b.y + dy
                    let bz = b.z + dz
                    if bx < 0 || by < 0 || bz < 0 || bx >= volume.bxCount || by >= volume.byCount || bz >= volume.bzCount {
                        continue
                    }
                    let flat = (bz * volume.byCount + by) * volume.bxCount + bx
                    if visitedBlockFlags[flat] == 0 {
                        visitedBlockFlags[flat] = 1
                        blocksToScan.append(SIMD3<Int>(bx, by, bz))
                    }
                }
            }
        }
    }

    var edgeToVertex: [GridEdgeKey: UInt32] = [:]
    edgeToVertex.reserveCapacity(max(2048, volume.activeBlocks.count * 48))
    var vertices: [SIMD3<Float>] = []
    vertices.reserveCapacity(max(2048, volume.activeBlocks.count * 48))
    var triangles: [SIMD3<UInt32>] = []
    triangles.reserveCapacity(max(4096, volume.activeBlocks.count * 96))

    for b in blocksToScan {
        let x0 = b.x * 8
        let y0 = b.y * 8
        let z0 = b.z * 8
        let x1 = min(x0 + 8, nx - 1)
        let y1 = min(y0 + 8, ny - 1)
        let z1 = min(z0 + 8, nz - 1)

        for z in z0..<z1 {
            for y in y0..<y1 {
                for x in x0..<x1 {
                    let v0 = volume.sampleTSDF(x, y, z)
                    let v1 = volume.sampleTSDF(x + 1, y, z)
                    let v2 = volume.sampleTSDF(x, y + 1, z)
                    let v3 = volume.sampleTSDF(x + 1, y + 1, z)
                    let v4 = volume.sampleTSDF(x, y, z + 1)
                    let v5 = volume.sampleTSDF(x + 1, y, z + 1)
                    let v6 = volume.sampleTSDF(x, y + 1, z + 1)
                    let v7 = volume.sampleTSDF(x + 1, y + 1, z + 1)

                    var mask = 0
                    if v0 < 0 { mask |= 1 }
                    if v1 < 0 { mask |= 2 }
                    if v2 < 0 { mask |= 4 }
                    if v3 < 0 { mask |= 8 }
                    if v4 < 0 { mask |= 16 }
                    if v5 < 0 { mask |= 32 }
                    if v6 < 0 { mask |= 64 }
                    if v7 < 0 { mask |= 128 }
                    if mask == 0 || mask == 255 { continue }

                    let vals = (v0, v1, v2, v3, v4, v5, v6, v7)
                    let keys = (
                        packNodeKey(x, y, z),
                        packNodeKey(x + 1, y, z),
                        packNodeKey(x, y + 1, z),
                        packNodeKey(x + 1, y + 1, z),
                        packNodeKey(x, y, z + 1),
                        packNodeKey(x + 1, y, z + 1),
                        packNodeKey(x, y + 1, z + 1),
                        packNodeKey(x + 1, y + 1, z + 1)
                    )
                    let pts = (
                        volume.voxelCenter(x, y, z),
                        volume.voxelCenter(x + 1, y, z),
                        volume.voxelCenter(x, y + 1, z),
                        volume.voxelCenter(x + 1, y + 1, z),
                        volume.voxelCenter(x, y, z + 1),
                        volume.voxelCenter(x + 1, y, z + 1),
                        volume.voxelCenter(x, y + 1, z + 1),
                        volume.voxelCenter(x + 1, y + 1, z + 1)
                    )

                    for (a, c0, c1, d) in kKuhnTetrahedra {
                        emitTetrahedron(
                            a, c0, c1, d,
                            vals: vals, keys: keys, pts: pts,
                            edgeToVertex: &edgeToVertex,
                            vertices: &vertices,
                            triangles: &triangles
                        )
                    }
                }
            }
        }
    }

    // Topology-preserving Nehab-style normal-guided smoothing pass when PS normals are present
    if !vertices.isEmpty && !triangles.isEmpty {
        var nbrSum = [SIMD3<Float>](repeating: SIMD3<Float>(0, 0, 0), count: vertices.count)
        var nbrCnt = [Int32](repeating: 0, count: vertices.count)
        for t in triangles {
            let a = Int(t.x), b = Int(t.y), c = Int(t.z)
            nbrSum[a] += vertices[b] + vertices[c]; nbrCnt[a] += 2
            nbrSum[b] += vertices[a] + vertices[c]; nbrCnt[b] += 2
            nbrSum[c] += vertices[a] + vertices[b]; nbrCnt[c] += 2
        }
        let maxDisp = volume.voxelSizeMm * 0.25
        for i in 0..<vertices.count where nbrCnt[i] > 0 {
            let v = vertices[i]
            let g = (v - volume.originMm) / volume.voxelSizeMm - SIMD3<Float>(repeating: 0.5)
            let gx = Int(round(g.x)), gy = Int(round(g.y)), gz = Int(round(g.z))
            if let psN = volume.samplePSNormal(gx, gy, gz) {
                let avg = nbrSum[i] / Float(nbrCnt[i])
                // Project neighbor delta along PS normal to align local surface tangents cleanly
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
    return pruneTinyFloatingComponents(rawMesh, minFraction: 0.01)
}

/// Remove tiny disconnected floating noise shells (< minFraction of largest component) using O(V+F) Union-Find.
/// Preserves exact watertightness because every kept component is an intact closed manifold shell.
func pruneTinyFloatingComponents(_ mesh: IndexedMesh, minFraction: Double = 0.01) -> IndexedMesh {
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

    for tri in mesh.triangles {
        let a = Int32(tri.x), b = Int32(tri.y), c = Int32(tri.z)
        unite(a, b)
        unite(b, c)
    }

    var compFaceCounts: [Int32: Int] = [:]
    for tri in mesh.triangles {
        let r = find(Int32(tri.x))
        compFaceCounts[r, default: 0] += 1
    }
    guard let maxFaces = compFaceCounts.values.max(), compFaceCounts.count > 1 else {
        return mesh
    }
    let threshold = max(1, Int(Double(maxFaces) * minFraction))
    var keepRoots = Set<Int32>()
    for (r, cnt) in compFaceCounts where cnt >= threshold {
        keepRoots.insert(r)
    }
    if keepRoots.count == compFaceCounts.count {
        return mesh
    }

    var remap = [Int32](repeating: -1, count: vCount)
    var newVerts: [SIMD3<Float>] = []
    newVerts.reserveCapacity(vCount)
    var newTris: [SIMD3<UInt32>] = []
    newTris.reserveCapacity(fCount)

    for tri in mesh.triangles {
        let r = find(Int32(tri.x))
        guard keepRoots.contains(r) else { continue }
        let idxA = Int(tri.x), idxB = Int(tri.y), idxC = Int(tri.z)
        if remap[idxA] < 0 { remap[idxA] = Int32(newVerts.count); newVerts.append(mesh.vertices[idxA]) }
        if remap[idxB] < 0 { remap[idxB] = Int32(newVerts.count); newVerts.append(mesh.vertices[idxB]) }
        if remap[idxC] < 0 { remap[idxC] = Int32(newVerts.count); newVerts.append(mesh.vertices[idxC]) }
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
    @inline(__always)
    func center(_ x: Int, _ y: Int, _ z: Int) -> SIMD3<Float> {
        originMm + SIMD3<Float>(Float(x) + 0.5, Float(y) + 0.5, Float(z) + 0.5) * voxelSizeMm
    }

    var edgeToVertex: [GridEdgeKey: UInt32] = [:]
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
                if v0 < 0 { mask |= 1 }
                if v1 < 0 { mask |= 2 }
                if v2 < 0 { mask |= 4 }
                if v3 < 0 { mask |= 8 }
                if v4 < 0 { mask |= 16 }
                if v5 < 0 { mask |= 32 }
                if v6 < 0 { mask |= 64 }
                if v7 < 0 { mask |= 128 }
                if mask == 0 || mask == 255 { continue }

                let vals = (v0, v1, v2, v3, v4, v5, v6, v7)
                let keys = (
                    packNodeKey(x, y, z),
                    packNodeKey(x + 1, y, z),
                    packNodeKey(x, y + 1, z),
                    packNodeKey(x + 1, y + 1, z),
                    packNodeKey(x, y, z + 1),
                    packNodeKey(x + 1, y, z + 1),
                    packNodeKey(x, y + 1, z + 1),
                    packNodeKey(x + 1, y + 1, z + 1)
                )
                let pts = (
                    center(x, y, z),
                    center(x + 1, y, z),
                    center(x, y + 1, z),
                    center(x + 1, y + 1, z),
                    center(x, y, z + 1),
                    center(x + 1, y, z + 1),
                    center(x, y + 1, z + 1),
                    center(x + 1, y + 1, z + 1)
                )
                for (a, c0, c1, d) in kKuhnTetrahedra {
                    emitTetrahedron(
                        a, c0, c1, d,
                        vals: vals, keys: keys, pts: pts,
                        edgeToVertex: &edgeToVertex,
                        vertices: &vertices,
                        triangles: &triangles
                    )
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
    return pruneTinyFloatingComponents(rawMesh, minFraction: 0.01)
}
