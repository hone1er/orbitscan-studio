// SPDX-License-Identifier: AGPL-3.0-or-later
import Foundation
import RealityKit
import simd

enum BoxedRawError: Error, CustomStringConvertible {
    case symlinkRefused(String)
    case fileTooLarge(Int)
    case invalidJSON(String)

    var description: String {
        switch self {
        case .symlinkRefused(let path):
            return "Refusing symlinked file path: \(path)"
        case .fileTooLarge(let bytes):
            return "Bounding box JSON exceeds 4 MiB safety limit (\(bytes) bytes)"
        case .invalidJSON(let msg):
            return msg
        }
    }
}

struct ParsedOrientedBox {
    let center: SIMD3<Float>
    let extent: SIMD3<Float>
    let rotation: simd_quatf
}

private func parseFiniteDoubleArray(_ raw: Any?, expectedCount: Int, field: String) throws -> [Double] {
    guard let arr = raw as? [Any], arr.count == expectedCount else {
        throw BoxedRawError.invalidJSON("'\(field)' must be a JSON array of \(expectedCount) finite numbers")
    }
    var out: [Double] = []
    out.reserveCapacity(expectedCount)
    for elem in arr {
        if elem is Bool {
            throw BoxedRawError.invalidJSON("'\(field)' cannot contain boolean values")
        }
        guard let num = elem as? NSNumber else {
            throw BoxedRawError.invalidJSON("'\(field)' must contain numeric values")
        }
        let d = num.doubleValue
        guard d.isFinite else {
            throw BoxedRawError.invalidJSON("'\(field)' contains non-finite number")
        }
        out.append(d)
    }
    return out
}

func loadOrientedBoundingBoxJSON(from url: URL) throws -> ParsedOrientedBox {
    if isSymlink(url) || isSymlink(url.deletingLastPathComponent()) {
        throw BoxedRawError.symlinkRefused(url.path)
    }
    let attrs = try FileManager.default.attributesOfItem(atPath: url.path)
    if let sizeNum = attrs[.size] as? NSNumber, sizeNum.intValue > 4 * 1024 * 1024 {
        throw BoxedRawError.fileTooLarge(sizeNum.intValue)
    }

    let data = try Data(contentsOf: url)
    guard let obj = try JSONSerialization.jsonObject(with: data, options: []) as? [String: Any] else {
        throw BoxedRawError.invalidJSON("Bounding box JSON root must be an object")
    }

    let cVals = try parseFiniteDoubleArray(obj["center"], expectedCount: 3, field: "center")
    let eRaw = obj["extent"] ?? obj["extents"]
    let eVals = try parseFiniteDoubleArray(eRaw, expectedCount: 3, field: "extent")
    for v in eVals where v <= 1e-6 {
        throw BoxedRawError.invalidJSON("'extent' components must all be > 0")
    }

    let qVals = try parseFiniteDoubleArray(
        obj["rotation_quat_xyzw"],
        expectedCount: 4,
        field: "rotation_quat_xyzw"
    )
    let qNorm = sqrt(qVals[0] * qVals[0] + qVals[1] * qVals[1] + qVals[2] * qVals[2] + qVals[3] * qVals[3])
    guard qNorm.isFinite && qNorm > 1e-6 else {
        throw BoxedRawError.invalidJSON("'rotation_quat_xyzw' has near-zero norm")
    }

    let center = SIMD3<Float>(Float(cVals[0]), Float(cVals[1]), Float(cVals[2]))
    let extent = SIMD3<Float>(Float(eVals[0]), Float(eVals[1]), Float(eVals[2]))
    let quat = simd_quatf(
        ix: Float(qVals[0] / qNorm),
        iy: Float(qVals[1] / qNorm),
        iz: Float(qVals[2] / qNorm),
        r: Float(qVals[3] / qNorm)
    )
    return ParsedOrientedBox(center: center, extent: extent, rotation: quat)
}

@available(macOS 14.0, *)
func makeRequestGeometry(from parsed: ParsedOrientedBox) -> PhotogrammetrySession.Request.Geometry {
    let half = parsed.extent * 0.5
    // RealityKit's OrientedBoundingBox rotates `boundingBox` about the origin (`p_world = q.act(p_local)`),
    // so transform world-space `parsed.center` into the OBB's rotated local frame first while keeping
    // `Request.Geometry.transform` at identity (preserving the session's world coordinate frame).
    let localCenter = parsed.rotation.inverse.act(parsed.center)
    let box = BoundingBox(min: localCenter - half, max: localCenter + half)
    let obb = OrientedBoundingBox(orientation: parsed.rotation, boundingBox: box)
    return PhotogrammetrySession.Request.Geometry(orientedBounds: obb)
}

@available(macOS 13.0, *)
func writePointCloud(_ pointCloud: PhotogrammetrySession.PointCloud, to outputURL: URL) throws -> Int {
    let fm = FileManager.default
    let parentDir = outputURL.deletingLastPathComponent()
    if isSymlink(outputURL) || isSymlink(parentDir) {
        throw BoxedRawError.symlinkRefused(outputURL.path)
    }
    try fm.createDirectory(at: parentDir, withIntermediateDirectories: true)

    let validPoints = pointCloud.points.filter { pt in
        let p = pt.position
        return p.x.isFinite && p.y.isFinite && p.z.isFinite
    }

    if outputURL.pathExtension.lowercased() == "ply" {
        let header = """
        ply
        format binary_little_endian 1.0
        element vertex \(validPoints.count)
        property float x
        property float y
        property float z
        property uchar red
        property uchar green
        property uchar blue
        end_header

        """
        var blob = Data(header.utf8)
        blob.reserveCapacity(blob.count + validPoints.count * 15)
        for pt in validPoints {
            var x = pt.position.x.bitPattern.littleEndian
            var y = pt.position.y.bitPattern.littleEndian
            var z = pt.position.z.bitPattern.littleEndian
            withUnsafeBytes(of: &x) { blob.append(contentsOf: $0) }
            withUnsafeBytes(of: &y) { blob.append(contentsOf: $0) }
            withUnsafeBytes(of: &z) { blob.append(contentsOf: $0) }
            let c = pt.color
            blob.append(contentsOf: [c.x, c.y, c.z])
        }
        try blob.write(to: outputURL, options: .atomic)
        return validPoints.count
    }

    var coords: [[Double]] = []
    coords.reserveCapacity(validPoints.count)
    for pt in validPoints {
        let p = pt.position
        coords.append([Double(p.x), Double(p.y), Double(p.z)])
    }
    let payload: [String: Any] = [
        "point_count": coords.count,
        "points": coords
    ]
    let jsonData = try JSONSerialization.data(withJSONObject: payload, options: [])
    try jsonData.write(to: outputURL, options: .atomic)
    return coords.count
}
