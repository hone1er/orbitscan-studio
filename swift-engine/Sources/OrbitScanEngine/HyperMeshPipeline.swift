// SPDX-License-Identifier: AGPL-3.0-or-later
import Accelerate
import CoreGraphics
import CoreImage
import CoreImage.CIFilterBuiltins
import CoreVideo
import Darwin
import Foundation
import ImageIO
import Metal
import simd
import Vision

// MARK: - rig_poses.json v1 Schema

struct RigBoundsMm: Codable {
    let min: [Double]
    let max: [Double]
}

struct RigPoseView: Codable {
    let id: Int
    let image_path: String
    let mask_path: String?
    let depth_bin_path: String?
    let depth_width: Int?
    let depth_height: Int?
    let width: Int
    let height: Int
    let K: [[Double]]
    let R_world_to_cam: [[Double]]
    let t_world_to_cam_mm: [Double]
    let led_dir_cam: [Double]?
    // Contract W3-C optional backward-compatible extensions
    let ps_group_id: String?
    let led_mask: Int?
    let depth_source: String?
    let normal_bin_path: String?
}

struct RigPosesManifest: Codable {
    let schema_version: Int
    let units: String
    let world_frame: String
    let bounds_mm: RigBoundsMm
    let voxel_size_mm: Double?
    let views: [RigPoseView]
}

// MARK: - Metal Shader Struct Mirrors (100% 16-byte aligned float4/uint4)

private struct GPUVHCamera {
    var k: SIMD4<Float>
    var r0: SIMD4<Float>
    var r1: SIMD4<Float>
    var r2: SIMD4<Float>
    var width: UInt32
    var height: UInt32
    var maskOffset: UInt32
    var hasMask: UInt32
}

private struct GPUVHParams {
    var originAndVoxel: SIMD4<Float>
    var dimsAndViews: SIMD4<UInt32>
    var flags: SIMD4<Float>
    var votes: SIMD4<UInt32> // x = cameras that must see a voxel for it to survive
}

private struct GPUPMView {
    var k: SIMD4<Float>
    var r0: SIMD4<Float>
    var r1: SIMD4<Float>
    var r2: SIMD4<Float>
    var camCenter: SIMD4<Float>
    var width: UInt32
    var height: UInt32
    var imageOffset: UInt32
    var maskOffset: UInt32
    var hasMask: UInt32
    var depthOffset: UInt32
    var depthWidth: UInt32
    var depthHeight: UInt32
    var hasDepth: UInt32
    var mvsOffset: UInt32 = 0
    var pad1: UInt32 = 0
    var pad2: UInt32 = 0
}

private struct GPUPMParams {
    var hullOriginAndVoxel: SIMD4<Float>
    var hullDimsAndRef: SIMD4<UInt32>
    var neighborIndices: SIMD4<UInt32>
    var configU: SIMD4<UInt32>
    var configF: SIMD4<Float>
}

private struct GPUPMFilterParams {
    var dimsAndPad: SIMD4<UInt32>
}

private struct GPUTSDFView {
    var k: SIMD4<Float>
    var r0: SIMD4<Float>
    var r1: SIMD4<Float>
    var r2: SIMD4<Float>
    var width: UInt32
    var height: UInt32
    var depthOffset: UInt32
    var confOffset: UInt32
    var maskOffset: UInt32
    var hasMask: UInt32
    var normalOffset: UInt32
    var hasNormals: UInt32
    var extra: SIMD4<Float> // x = depthConfWeight (1.6 for truedepth, 1.0 default)
}

private struct GPUTSDFParams {
    var originAndVoxel: SIMD4<Float>
    var truncAndPad: SIMD4<Float>
    var counts: SIMD4<UInt32>
}

private struct GPUTSDFSmoothParams {
    var gridBlocksAndActive: SIMD4<UInt32>
    var weightsAndPad: SIMD4<Float>
}

private struct GPUTSDFBlockCoord {
    var coord: SIMD4<UInt32>
}

private struct GPUPSParams {
    var dimsAndCount: SIMD4<UInt32>
    var maskAndPad: SIMD4<UInt32>
    var imageOffsets0: SIMD4<UInt32>
    var imageOffsets1: SIMD4<UInt32>
    var lightDirs: (
        SIMD4<Float>, SIMD4<Float>, SIMD4<Float>, SIMD4<Float>,
        SIMD4<Float>, SIMD4<Float>, SIMD4<Float>, SIMD4<Float>
    )
    var r0: SIMD4<Float>
    var r1: SIMD4<Float>
    var r2: SIMD4<Float>
}

// MARK: - Strict Relative Path Containment

enum HyperMeshError: Error, CustomStringConvertible {
    case invalidManifest(String)
    case unsafePath(String)
    case metalUnavailable(String)
    case metalBuildFailed(String)
    case emptyReconstruction(String)

    var description: String {
        switch self {
        case .invalidManifest(let s): return "Invalid rig_poses.json: \(s)"
        case .unsafePath(let s): return "Unsafe path rejected: \(s)"
        case .metalUnavailable(let s): return "Metal unavailable: \(s)"
        case .metalBuildFailed(let s): return "Metal compute failure: \(s)"
        case .emptyReconstruction(let s): return "HyperMesh reconstruction failed: \(s)"
        }
    }
}

/// Strictly validate that `relativePath` is relative, traversal-free, symlink-free at every component,
/// and resolves strictly inside `rootDir`.
func resolveStrictRelativeFile(_ relativePath: String, inside rootDir: URL, label: String) throws -> URL {
    let trimmed = relativePath.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.isEmpty || trimmed.contains("\0") {
        throw HyperMeshError.unsafePath("\(label) is empty or contains NUL")
    }
    if trimmed.hasPrefix("/") || trimmed.hasPrefix("~") || trimmed.contains("\\") {
        throw HyperMeshError.unsafePath("\(label) must be strictly relative: \(relativePath)")
    }
    let parts = trimmed.split(separator: "/", omittingEmptySubsequences: false).map(String.init)
    var cur = rootDir
    for part in parts {
        if part.isEmpty || part == "." || part == ".." {
            throw HyperMeshError.unsafePath("\(label) contains forbidden path segment '\(part)': \(relativePath)")
        }
        cur = cur.appendingPathComponent(part)
        if isSymlink(cur) {
            throw HyperMeshError.unsafePath("\(label) traverses symlink component: \(cur.path)")
        }
    }
    guard isPathContained(cur, inside: rootDir) else {
        throw HyperMeshError.unsafePath("\(label) escapes input directory: \(relativePath)")
    }
    var isDir: ObjCBool = false
    guard FileManager.default.fileExists(atPath: cur.path, isDirectory: &isDir), !isDir.boolValue else {
        throw HyperMeshError.invalidManifest("\(label) file does not exist: \(relativePath)")
    }
    return cur
}

// MARK: - Safe MTLBinaryArchive-Cached Compute Pipelines

private final class HyperMeshMetalPipelines {
    let device: MTLDevice
    let commandQueue: MTLCommandQueue
    let carveVisualHull: MTLComputePipelineState
    let patchMatchMVS: MTLComputePipelineState
    let mvsPropagateDepth: MTLComputePipelineState
    let mvsMedianFilter: MTLComputePipelineState
    let mvsGeometricConsistency: MTLComputePipelineState
    let integrateSparseTSDF: MTLComputePipelineState
    let smoothSparseTSDF: MTLComputePipelineState
    let solvePhotometricStereo: MTLComputePipelineState
    let archiveCacheHit: Bool

    init(device: MTLDevice) throws {
        self.device = device
        guard let queue = device.makeCommandQueue() else {
            throw HyperMeshError.metalUnavailable("Failed to create MTLCommandQueue")
        }
        self.commandQueue = queue

        let source = OrbitScanEmbeddedShaders.combinedSource()
        let shaderHash = OrbitScanEmbeddedShaders.shaderTreeSHA256
        guard !source.isEmpty else {
            throw HyperMeshError.metalBuildFailed("Embedded Metal shader sources are empty")
        }

        let compileOpts = MTLCompileOptions()
        compileOpts.fastMathEnabled = true
        let library: MTLLibrary
        do {
            library = try device.makeLibrary(source: source, options: compileOpts)
        } catch {
            throw HyperMeshError.metalBuildFailed("Failed to compile embedded Metal shaders: \(error)")
        }

        // Safe non-symlink MTLBinaryArchive cache path
        let cacheInfo = Self.safeBinaryArchiveURL(shaderHash: shaderHash, deviceName: device.name)
        var existingArchive: MTLBinaryArchive? = nil
        var cacheHit = false
        if let archiveURL = cacheInfo, FileManager.default.fileExists(atPath: archiveURL.path), !isSymlink(archiveURL) {
            let desc = MTLBinaryArchiveDescriptor()
            desc.url = archiveURL
            if let loaded = try? device.makeBinaryArchive(descriptor: desc) {
                existingArchive = loaded
                cacheHit = true
            }
        }

        func buildPipeline(name: String) throws -> (MTLComputePipelineState, MTLComputePipelineDescriptor) {
            guard let fn = library.makeFunction(name: name) else {
                throw HyperMeshError.metalBuildFailed("Missing Metal kernel function '\(name)'")
            }
            let desc = MTLComputePipelineDescriptor()
            desc.computeFunction = fn
            if let arch = existingArchive {
                desc.binaryArchives = [arch]
            }
            let state = try device.makeComputePipelineState(descriptor: desc, options: [], reflection: nil)
            return (state, desc)
        }

        let (pVH, dVH) = try buildPipeline(name: "carve_visual_hull")
        let (pPM, dPM) = try buildPipeline(name: "mvs_narrow_band_patchmatch")
        let (pPMP, dPMP) = try buildPipeline(name: "mvs_propagate_depth")
        let (pPMF, dPMF) = try buildPipeline(name: "mvs_median_filter_depth")
        let (pPMG, dPMG) = try buildPipeline(name: "mvs_geometric_consistency")
        let (pTSDF, dTSDF) = try buildPipeline(name: "integrate_sparse_tsdf")
        let (pTSDFS, dTSDFS) = try buildPipeline(name: "smooth_sparse_tsdf")
        let (pPS, dPS) = try buildPipeline(name: "solve_photometric_stereo")

        self.carveVisualHull = pVH
        self.patchMatchMVS = pPM
        self.mvsPropagateDepth = pPMP
        self.mvsMedianFilter = pPMF
        self.mvsGeometricConsistency = pPMG
        self.integrateSparseTSDF = pTSDF
        self.smoothSparseTSDF = pTSDFS
        self.solvePhotometricStereo = pPS
        self.archiveCacheHit = cacheHit

        if !cacheHit, let archiveURL = cacheInfo {
            let desc = MTLBinaryArchiveDescriptor()
            if let newArchive = try? device.makeBinaryArchive(descriptor: desc) {
                try? newArchive.addComputePipelineFunctions(descriptor: dVH)
                try? newArchive.addComputePipelineFunctions(descriptor: dPM)
                try? newArchive.addComputePipelineFunctions(descriptor: dPMP)
                try? newArchive.addComputePipelineFunctions(descriptor: dPMF)
                try? newArchive.addComputePipelineFunctions(descriptor: dPMG)
                try? newArchive.addComputePipelineFunctions(descriptor: dTSDF)
                try? newArchive.addComputePipelineFunctions(descriptor: dTSDFS)
                try? newArchive.addComputePipelineFunctions(descriptor: dPS)
                Self.serializeArchiveSafely(newArchive, to: archiveURL)
            }
        }
    }

    private static func safeBinaryArchiveURL(shaderHash: String, deviceName: String) -> URL? {
        guard let cachesDir = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first else {
            return nil
        }
        if isSymlink(cachesDir) { return nil }
        let dir = cachesDir.appendingPathComponent("OrbitScanHyperMeshMetalCache", isDirectory: true)
        if isSymlink(dir) { return nil }
        do {
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        } catch {
            return nil
        }
        if isSymlink(dir) { return nil }
        let safeDev = deviceName.replacingOccurrences(of: "[^A-Za-z0-9_-]", with: "_", options: .regularExpression)
        let shortHash = String(shaderHash.prefix(16))
        let url = dir.appendingPathComponent("hypermesh_\(shortHash)_\(safeDev).metallibarchive")
        if isSymlink(url) { return nil }
        return url
    }

    private static func serializeArchiveSafely(_ archive: MTLBinaryArchive, to destURL: URL) {
        let parent = destURL.deletingLastPathComponent()
        if isSymlink(parent) || isSymlink(destURL) { return }
        let tmp = parent.appendingPathComponent(".\(destURL.lastPathComponent).tmp.\(getpid())")
        if isSymlink(tmp) { return }
        do {
            try archive.serialize(to: tmp)
            if !isSymlink(destURL) {
                _ = rename(tmp.path, destURL.path)
            } else {
                unlink(tmp.path)
            }
        } catch {
            unlink(tmp.path)
        }
    }
}

// MARK: - Loaded View Data

private struct LoadedView {
    let id: Int
    let width: Int
    let height: Int
    let k: SIMD4<Float>
    let r0: SIMD4<Float>
    let r1: SIMD4<Float>
    let r2: SIMD4<Float>
    let camCenter: SIMD3<Float>
    let opticalAxisW: SIMD3<Float>
    let imageOffset: Int
    let maskOffset: Int
    let hasMask: Bool
    let usedVisionMask: Bool
    let depthOffset: Int
    let depthWidth: Int
    let depthHeight: Int
    let hasDepth: Bool
    let depthSource: String?
    let ledDirCam: SIMD3<Float>?
    let psGroupId: String?
    let ledMask: Int?
    let normalBinURL: URL?
    let srcWidth: Int
    let srcHeight: Int
}

// MARK: - Image / Mask / Depth Loaders

private struct UncheckedRawPtr: @unchecked Sendable {
    let base: UnsafeMutableRawPointer
}

private struct ViewLoadJob: Sendable {
    let imgURL: URL
    let maskURL: URL?
    let generateVisionMask: Bool
    let maskDilateFrac: Double
    let depthURL: URL?
    let srcW: Int
    let srcH: Int
    let targetW: Int
    let targetH: Int
    let imageOffset: Int
    let maskOffset: Int
    let depthOffset: Int
    let rawDepthW: Int
    let rawDepthH: Int
    let effectiveDepthW: Int
    let effectiveDepthH: Int
    let depthExifRotate: Int
    let isTrueDepth: Bool
    let camDistToBoundsCenterMm: Float
}

private struct HyperMeshDepthSidecarMeta: Codable {
    let orientation: Int?
}

private let kMaxDepthSidecarJsonBytes: Int64 = 2 * 1024 * 1024

/// EXIF orientation (1...8) of a photo, or 1 when it has none.
private func exifOrientation(of src: CGImageSource) -> Int {
    guard let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [String: Any],
          let ori = props[kCGImagePropertyOrientation as String] as? Int,
          (1...8).contains(ori) else {
        return 1
    }
    return ori
}

/// Decode a CGImage once and upright, using ImageIO direct downscaled thumbnail decoding when the source
/// image exceeds the target working resolution.
///
/// `srcW`/`srcH`, `K` and the pose in `rig_poses.json` all describe the upright photo, but an iPhone stores a
/// portrait photo sideways with an EXIF orientation. Decoding it without that turn puts every pixel in the wrong place.
private func decodeWorkingCGImage(
    url: URL,
    srcW: Int,
    srcH: Int,
    targetW: Int,
    targetH: Int
) throws -> CGImage {
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil) else {
        throw HyperMeshError.invalidManifest("Failed to open image source: \(url.lastPathComponent)")
    }
    let maxTarget = max(targetW, targetH)
    let needsDownscale = max(srcW, srcH) > maxTarget
    let isTurned = exifOrientation(of: src) != 1
    if needsDownscale || isTurned {
        let thumbOpts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceThumbnailMaxPixelSize: needsDownscale ? maxTarget : kMaxViewDim,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceShouldCacheImmediately: false
        ]
        if let thumb = CGImageSourceCreateThumbnailAtIndex(src, 0, thumbOpts as CFDictionary) {
            return thumb
        }
    }
    // The full decode ignores EXIF orientation, so it is only safe for a photo that is already upright.
    if !isTurned, let full = CGImageSourceCreateImageAtIndex(src, 0, nil) {
        return full
    }
    throw HyperMeshError.invalidManifest("Failed to decode image: \(url.lastPathComponent)")
}

private func rasterizeGrayscaleUInt8Into(
    cgImage: CGImage,
    urlName: String,
    targetW: Int,
    targetH: Int,
    destPtr: UnsafeMutableRawPointer
) throws {
    let colorSpace = CGColorSpaceCreateDeviceGray()
    guard let ctx = CGContext(
        data: destPtr,
        width: targetW,
        height: targetH,
        bitsPerComponent: 8,
        bytesPerRow: targetW,
        space: colorSpace,
        bitmapInfo: CGImageAlphaInfo.none.rawValue
    ) else {
        throw HyperMeshError.invalidManifest("Failed to rasterize grayscale buffer for \(urlName)")
    }
    ctx.interpolationQuality = .low
    ctx.draw(cgImage, in: CGRect(x: 0, y: 0, width: targetW, height: targetH))
}

/// Fast grayscale decode directly into a target raw buffer, using ImageIO direct downscaled thumbnail
/// decoding when the source image exceeds working resolution.
private func decodeGrayscaleUInt8Into(
    url: URL,
    srcW: Int,
    srcH: Int,
    targetW: Int,
    targetH: Int,
    destPtr: UnsafeMutableRawPointer
) throws {
    let cgImage = try decodeWorkingCGImage(url: url, srcW: srcW, srcH: srcH, targetW: targetW, targetH: targetH)
    try rasterizeGrayscaleUInt8Into(
        cgImage: cgImage,
        urlName: url.lastPathComponent,
        targetW: targetW,
        targetH: targetH,
        destPtr: destPtr
    )
}

/// Vision runs on a copy of the photo no larger than 512 px.
private func visionWorkSize(targetW: Int, targetH: Int) -> (width: Int, height: Int, scale: Double) {
    let maxSide = max(targetW, targetH)
    let scale = maxSide > 512 ? 512.0 / Double(maxSide) : 1.0
    return (
        max(16, Int((Double(targetW) * scale).rounded())),
        max(16, Int((Double(targetH) * scale).rounded())),
        scale
    )
}

/// How far, in pixels at Vision's working size, a mask is grown so it never cuts into the part.
private func visionDilateRadius(workW: Int, workH: Int, dilateFrac: Double) -> Double {
    let radius = Double(min(workW, workH)) * max(0.0, min(0.10, dilateFrac))
    return radius >= 0.75 ? min(radius, 32.0) : 0.0
}

private let kVisionBinaryLUT: [Pixel_8] = (0..<256).map { $0 >= 96 ? 255 : 0 }
private let kVisionUpscaleLUT: [Pixel_8] = (0..<256).map { $0 >= 128 ? 255 : 0 }

@available(macOS 14.0, *)
private func selectHyperMeshCentralInstances(observation: VNInstanceMaskObservation) -> IndexSet {
    let all = observation.allInstances
    if all.count <= 1 {
        return all
    }
    let instPB = observation.instanceMask
    CVPixelBufferLockBaseAddress(instPB, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(instPB, .readOnly) }

    let w = CVPixelBufferGetWidth(instPB)
    let h = CVPixelBufferGetHeight(instPB)
    let bpr = CVPixelBufferGetBytesPerRow(instPB)
    guard let base = CVPixelBufferGetBaseAddress(instPB)?.assumingMemoryBound(to: UInt8.self),
          w > 0, h > 0 else {
        return all
    }

    let step = max(1, max(w, h) / 256)
    var countById: [Int: Int] = [:]
    var sumXById: [Int: Double] = [:]
    var sumYById: [Int: Double] = [:]
    var borderById: [Int: Int] = [:]

    let borderMarginX = max(2, Int(Double(w) * 0.03))
    let borderMarginY = max(2, Int(Double(h) * 0.03))
    var sampledTotal = 0

    for y in stride(from: 0, to: h, by: step) {
        let rowPtr = base.advanced(by: y * bpr)
        let isBorderY = (y < borderMarginY || y >= h - borderMarginY)
        for x in stride(from: 0, to: w, by: step) {
            sampledTotal += 1
            let id = Int(rowPtr[x])
            if id == 0 { continue }
            countById[id, default: 0] += 1
            sumXById[id, default: 0.0] += Double(x) / Double(w)
            sumYById[id, default: 0.0] += Double(y) / Double(h)
            if isBorderY || x < borderMarginX || x >= w - borderMarginX {
                borderById[id, default: 0] += 1
            }
        }
    }

    let totalPx = Double(max(1, sampledTotal))
    var scores: [(id: Int, score: Double, cx: Double, cy: Double)] = []
    for id in all {
        let cnt = countById[id] ?? 0
        if cnt < 4 { continue }
        let cx = (sumXById[id] ?? 0.5) / Double(cnt)
        let cy = (sumYById[id] ?? 0.5) / Double(cnt)
        let distSq = (cx - 0.5) * (cx - 0.5) + (cy - 0.5) * (cy - 0.5)
        let areaFrac = Double(cnt) / totalPx
        let borderFrac = Double(borderById[id] ?? 0) / Double(cnt)
        let score = exp(-5.0 * distSq) * sqrt(max(areaFrac, 1e-6)) * max(0.15, 1.0 - 0.75 * borderFrac)
        scores.append((id: id, score: score, cx: cx, cy: cy))
    }

    guard let best = scores.max(by: { $0.score < $1.score }) else {
        return all
    }

    var selected = IndexSet()
    selected.insert(best.id)
    for item in scores where item.id != best.id {
        let dToBest = hypot(item.cx - best.cx, item.cy - best.cy)
        let dToCenter = hypot(item.cx - 0.5, item.cy - 0.5)
        if dToCenter < 0.25 && dToBest < 0.25 && item.score >= best.score * 0.35 {
            selected.insert(item.id)
        }
    }
    return selected
}

/// Lightweight 512px Apple Vision ANE foreground masking writing binary 0/255 directly into `destPtr`.
/// On Vision error, macOS < 14, or degenerate coverage (< 0.4% or > 92%), fills `destPtr` with 255
/// (neutral — never wrongly carves the part) and returns false.
private func generateVisionMaskInto(
    cgImage: CGImage,
    targetW: Int,
    targetH: Int,
    dilateFrac: Double,
    destPtr: UnsafeMutableRawPointer,
    ciContext: CIContext
) -> Bool {
    let pixelCount = targetW * targetH
    @inline(__always)
    func fillNeutral() -> Bool {
        memset(destPtr, 255, pixelCount)
        return false
    }

    guard #available(macOS 14.0, *), targetW > 0, targetH > 0 else {
        return fillNeutral()
    }

    let (workW, workH, _) = visionWorkSize(targetW: targetW, targetH: targetH)

    var workCI = CIImage(cgImage: cgImage)
    let origExtent = workCI.extent
    if Int(origExtent.width.rounded()) != workW || Int(origExtent.height.rounded()) != workH {
        workCI = workCI
            .transformed(by: CGAffineTransform(
                scaleX: CGFloat(workW) / max(origExtent.width, 1.0),
                y: CGFloat(workH) / max(origExtent.height, 1.0)
            ))
            .cropped(to: CGRect(x: 0, y: 0, width: workW, height: workH))
    }

    let handler = VNImageRequestHandler(ciImage: workCI, options: [:])
    let request = VNGenerateForegroundInstanceMaskRequest()
    do {
        try handler.perform([request])
    } catch {
        return fillNeutral()
    }
    guard let obs = request.results?.first, !obs.allInstances.isEmpty else {
        return fillNeutral()
    }

    let chosen = selectHyperMeshCentralInstances(observation: obs)
    guard !chosen.isEmpty,
          let floatMaskPB = try? obs.generateScaledMaskForImage(forInstances: chosen, from: handler) else {
        return fillNeutral()
    }

    var maskCI = CIImage(cvPixelBuffer: floatMaskPB)
    let mx = maskCI.extent
    if Int(mx.width.rounded()) != workW || Int(mx.height.rounded()) != workH {
        maskCI = maskCI.transformed(by: CGAffineTransform(
            scaleX: CGFloat(workW) / max(mx.width, 1.0),
            y: CGFloat(workH) / max(mx.height, 1.0)
        ))
    }
    maskCI = maskCI.cropped(to: CGRect(x: 0, y: 0, width: workW, height: workH))

    let dilateRadius = visionDilateRadius(workW: workW, workH: workH, dilateFrac: dilateFrac)
    if dilateRadius > 0 {
        let dilate = CIFilter.morphologyMaximum()
        dilate.inputImage = maskCI
        dilate.radius = Float(dilateRadius)
        if let dilated = dilate.outputImage {
            maskCI = dilated.cropped(to: CGRect(x: 0, y: 0, width: workW, height: workH))
        }
    }

    var smallPBOpt: CVPixelBuffer?
    let pbAttrs: [String: Any] = [kCVPixelBufferIOSurfacePropertiesKey as String: [:]]
    let pbStatus = CVPixelBufferCreate(
        kCFAllocatorDefault,
        workW,
        workH,
        kCVPixelFormatType_OneComponent8,
        pbAttrs as CFDictionary,
        &smallPBOpt
    )
    guard pbStatus == kCVReturnSuccess, let smallPB = smallPBOpt else {
        return fillNeutral()
    }
    // Render via CVPixelBuffer (matching TurboIngestion.swift) so row 0 is strictly top-down
    ciContext.render(
        maskCI,
        to: smallPB,
        bounds: CGRect(x: 0, y: 0, width: workW, height: workH),
        colorSpace: CGColorSpaceCreateDeviceGray()
    )

    CVPixelBufferLockBaseAddress(smallPB, [])
    defer { CVPixelBufferUnlockBaseAddress(smallPB, []) }
    guard let smallBase = CVPixelBufferGetBaseAddress(smallPB) else {
        return fillNeutral()
    }
    let smallBpr = CVPixelBufferGetBytesPerRow(smallPB)

    // Binarize at 512px working resolution and check coverage via Accelerate vImage
    var smallBuf = vImage_Buffer(
        data: smallBase,
        height: vImagePixelCount(workH),
        width: vImagePixelCount(workW),
        rowBytes: smallBpr
    )
    let lutErr = kVisionBinaryLUT.withUnsafeBufferPointer { lutPtr in
        vImageTableLookUp_Planar8(&smallBuf, &smallBuf, lutPtr.baseAddress!, vImage_Flags(kvImageNoFlags))
    }
    guard lutErr == kvImageNoError else { return fillNeutral() }

    var hist = [vImagePixelCount](repeating: 0, count: 256)
    guard vImageHistogramCalculation_Planar8(&smallBuf, &hist, vImage_Flags(kvImageNoFlags)) == kvImageNoError else {
        return fillNeutral()
    }
    let fgFrac = Double(hist[255]) / Double(max(1, workW * workH))
    guard fgFrac >= 0.01 && fgFrac <= 0.92 else {
        return fillNeutral()
    }

    if workW == targetW && workH == targetH {
        if smallBpr == targetW {
            memcpy(destPtr, smallBase, pixelCount)
        } else {
            for y in 0..<targetH {
                memcpy(destPtr.advanced(by: y * targetW), smallBase.advanced(by: y * smallBpr), targetW)
            }
        }
        return true
    }

    // Resize cleanly into destPtr + crisp binary LUT
    var dstBuf = vImage_Buffer(
        data: destPtr,
        height: vImagePixelCount(targetH),
        width: vImagePixelCount(targetW),
        rowBytes: targetW
    )
    guard vImageScale_Planar8(&smallBuf, &dstBuf, nil, vImage_Flags(kvImageNoFlags)) == kvImageNoError else {
        return fillNeutral()
    }
    let upErr = kVisionUpscaleLUT.withUnsafeBufferPointer { lutPtr in
        vImageTableLookUp_Planar8(&dstBuf, &dstBuf, lutPtr.baseAddress!, vImage_Flags(kvImageNoFlags))
    }
    return (upErr == kvImageNoError) ? true : fillNeutral()
}

/// EXIF orientation that turns the raw depth map upright: `"orientation"` from the sibling non-symlink
/// `<stem>_depth.json` (<= 2 MiB, strictly contained in `inputDir`), else the photo's own tag.
private func readDepthSidecarOrientation(
    depthURL: URL,
    imgURL: URL,
    inputDir: URL
) -> Int {
    let depthStem = depthURL.deletingPathExtension().lastPathComponent
    let imgStem = imgURL.deletingPathExtension().lastPathComponent
    let depthDir = depthURL.deletingLastPathComponent()
    let candidates: [URL] = [
        depthURL.deletingPathExtension().appendingPathExtension("json"),
        depthDir.appendingPathComponent("\(depthStem)_depth.json"),
        inputDir.appendingPathComponent("\(imgStem)_depth.json")
    ]
    for metaURL in candidates {
        if isSymlink(metaURL) || !isPathContained(metaURL, inside: inputDir) {
            continue
        }
        var st = stat()
        guard lstat(metaURL.path, &st) == 0,
              (st.st_mode & S_IFMT) == S_IFREG,
              Int64(st.st_size) > 0,
              Int64(st.st_size) <= kMaxDepthSidecarJsonBytes else {
            continue
        }
        if let data = try? Data(contentsOf: metaURL),
           let meta = try? JSONDecoder().decode(HyperMeshDepthSidecarMeta.self, from: data),
           let ori = meta.orientation,
           (1...8).contains(ori) {
            return ori
        }
    }
    guard let src = CGImageSourceCreateWithURL(imgURL as CFURL, nil) else { return 1 }
    return exifOrientation(of: src)
}

/// Turn a float32 depth array upright for EXIF orientations 2...8 (matching `TurboIngestion.swift` exactly).
private func rotateFloat32DepthExif(
    _ srcVals: [Float],
    width: Int,
    height: Int,
    orientation: Int
) -> [Float] {
    guard (2...8).contains(orientation), width > 0, height > 0, srcVals.count == width * height else {
        return srcVals
    }
    let swaps = (5...8).contains(orientation)
    let outW = swaps ? height : width
    let outH = swaps ? width : height
    var dstVals = [Float](repeating: 0.0, count: outW * outH)
    let srcBytesPerRow = width * MemoryLayout<Float>.size
    let dstBytesPerRow = outW * MemoryLayout<Float>.size

    let ok: Bool = srcVals.withUnsafeBytes { srcRaw in
        dstVals.withUnsafeMutableBytes { dstRaw in
            guard let srcPtr = srcRaw.baseAddress, let dstPtr = dstRaw.baseAddress else { return false }
            var srcBuf = vImage_Buffer(
                data: UnsafeMutableRawPointer(mutating: srcPtr),
                height: vImagePixelCount(height),
                width: vImagePixelCount(width),
                rowBytes: srcBytesPerRow
            )
            var dstBuf = vImage_Buffer(
                data: dstPtr,
                height: vImagePixelCount(outH),
                width: vImagePixelCount(outW),
                rowBytes: dstBytesPerRow
            )
            var err: vImage_Error = kvImageNoError
            switch orientation {
            case 2:
                err = vImageHorizontalReflect_PlanarF(&srcBuf, &dstBuf, vImage_Flags(kvImageNoFlags))
            case 3:
                err = vImageRotate90_PlanarF(&srcBuf, &dstBuf, UInt8(kRotate180DegreesClockwise), 0.0, vImage_Flags(kvImageNoFlags))
            case 4:
                err = vImageVerticalReflect_PlanarF(&srcBuf, &dstBuf, vImage_Flags(kvImageNoFlags))
            case 5:
                var tmp = [Float](repeating: 0.0, count: outW * outH)
                err = tmp.withUnsafeMutableBytes { tmpRaw in
                    var tmpBuf = vImage_Buffer(
                        data: tmpRaw.baseAddress!,
                        height: vImagePixelCount(outH),
                        width: vImagePixelCount(outW),
                        rowBytes: dstBytesPerRow
                    )
                    let rErr = vImageRotate90_PlanarF(&srcBuf, &tmpBuf, UInt8(kRotate90DegreesClockwise), 0.0, vImage_Flags(kvImageNoFlags))
                    guard rErr == kvImageNoError else { return rErr }
                    return vImageHorizontalReflect_PlanarF(&tmpBuf, &dstBuf, vImage_Flags(kvImageNoFlags))
                }
            case 6:
                err = vImageRotate90_PlanarF(&srcBuf, &dstBuf, UInt8(kRotate90DegreesClockwise), 0.0, vImage_Flags(kvImageNoFlags))
            case 7:
                var tmp = [Float](repeating: 0.0, count: outW * outH)
                err = tmp.withUnsafeMutableBytes { tmpRaw in
                    var tmpBuf = vImage_Buffer(
                        data: tmpRaw.baseAddress!,
                        height: vImagePixelCount(outH),
                        width: vImagePixelCount(outW),
                        rowBytes: dstBytesPerRow
                    )
                    let rErr = vImageRotate90_PlanarF(&srcBuf, &tmpBuf, UInt8(kRotate90DegreesClockwise), 0.0, vImage_Flags(kvImageNoFlags))
                    guard rErr == kvImageNoError else { return rErr }
                    return vImageVerticalReflect_PlanarF(&tmpBuf, &dstBuf, vImage_Flags(kvImageNoFlags))
                }
            case 8:
                err = vImageRotate90_PlanarF(&srcBuf, &dstBuf, UInt8(kRotate90DegreesCounterClockwise), 0.0, vImage_Flags(kvImageNoFlags))
            default:
                return false
            }
            return err == kvImageNoError
        }
    }
    return ok ? dstVals : srcVals
}

/// Edge-preserving 3x3 bilateral-median pre-filter (sigma_d = 3.0 mm) on native-resolution depth maps.
/// Rejects single-pixel spikes via local median, preserves sharp step edges (> 2.5 * sigma_d cutoff),
/// and ignores <= 0 / non-finite values.
private func bilateralMedianFilterDepth(
    _ raw: [Float],
    width: Int,
    height: Int,
    sigmaD: Float = 3.0
) -> [Float] {
    var out = [Float](repeating: 0.0, count: raw.count)
    let inv2Sigma2: Float = 0.5 / (sigmaD * sigmaD)
    let edgeCutoff: Float = sigmaD * 2.5
    let spikeThresh: Float = sigmaD * 1.5
    let spatialW: (Float, Float, Float) = (1.0, 0.75, 0.5) // center, axial, diagonal

    raw.withUnsafeBufferPointer { src in
        out.withUnsafeMutableBufferPointer { dst in
            var buf = (Float(0), Float(0), Float(0), Float(0), Float(0), Float(0), Float(0), Float(0), Float(0))
            for y in 0..<height {
                let rowOff = y * width
                for x in 0..<width {
                    let c = src[rowOff + x]
                    if !c.isFinite || c <= 0.0 {
                        dst[rowOff + x] = 0.0
                        continue
                    }
                    var nCount = 0
                    withUnsafeMutablePointer(to: &buf) { bp in
                        let arr = UnsafeMutableRawPointer(bp).assumingMemoryBound(to: Float.self)
                        for dy in -1...1 {
                            let sy = y + dy
                            if sy < 0 || sy >= height { continue }
                            let sRow = sy * width
                            for dx in -1...1 {
                                let sx = x + dx
                                if sx < 0 || sx >= width { continue }
                                let v = src[sRow + sx]
                                if v.isFinite && v > 0.0 {
                                    arr[nCount] = v
                                    nCount += 1
                                }
                            }
                        }
                        if nCount < 3 {
                            dst[rowOff + x] = c
                            return
                        }
                        // Insertion sort for median
                        for i in 1..<nCount {
                            let key = arr[i]
                            var j = i - 1
                            while j >= 0 && arr[j] > key {
                                arr[j + 1] = arr[j]
                                j -= 1
                            }
                            arr[j + 1] = key
                        }
                        let med = arr[nCount >> 1]
                        let ref = abs(c - med) <= spikeThresh ? c : med

                        var wSum: Float = 0.0
                        var vSum: Float = 0.0
                        for dy in -1...1 {
                            let sy = y + dy
                            if sy < 0 || sy >= height { continue }
                            let sRow = sy * width
                            for dx in -1...1 {
                                let sx = x + dx
                                if sx < 0 || sx >= width { continue }
                                let v = src[sRow + sx]
                                if !v.isFinite || v <= 0.0 { continue }
                                let diff = abs(v - ref)
                                if diff > edgeCutoff { continue }
                                let sw: Float = (dx == 0 && dy == 0) ? spatialW.0 : ((dx == 0 || dy == 0) ? spatialW.1 : spatialW.2)
                                let w = sw * exp(-(diff * diff) * inv2Sigma2)
                                vSum += v * w
                                wSum += w
                            }
                        }
                        dst[rowOff + x] = wSum > 1e-6 ? (vSum / wSum) : med
                    }
                }
            }
        }
    }
    return out
}

private let kMaxPosesJsonBytes: Int64 = 32 * 1024 * 1024
private let kMaxHyperMeshViews: Int = 512
private let kMaxSilhouetteSamples = 12

/// Save up to 12 evenly spread foreground masks as `<output-dir>/silhouette_samples/*.png` plus `index.json`, so
/// the server can check the finished mesh against what the photos show. Returns how many were saved.
private func writeSilhouetteSamples(
    views: [LoadedView],
    candidates: [Int],
    masks: UnsafeMutableRawPointer,
    visionDilateFrac: Double,
    outputDir: URL
) throws -> Int {
    let dir = outputDir.appendingPathComponent("silhouette_samples", isDirectory: true)
    if isSymlink(outputDir) || isSymlink(dir) {
        throw HyperMeshError.unsafePath("Refusing symlinked silhouette sample directory: \(dir.path)")
    }
    try? FileManager.default.removeItem(at: dir)
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)

    let count = min(kMaxSilhouetteSamples, candidates.count)
    var samples: [[String: Any]] = []
    for i in 0..<count {
        let viewIndex = candidates[i * candidates.count / count]
        let v = views[viewIndex]
        guard let ctx = CGContext(
                  data: masks.advanced(by: v.maskOffset),
                  width: v.width,
                  height: v.height,
                  bitsPerComponent: 8,
                  bytesPerRow: v.width,
                  space: CGColorSpaceCreateDeviceGray(),
                  bitmapInfo: CGImageAlphaInfo.none.rawValue
              ),
              let image = ctx.makeImage() else {
            continue
        }
        let name = String(format: "view_%04d.png", viewIndex)
        guard let dst = CGImageDestinationCreateWithURL(
                  dir.appendingPathComponent(name) as CFURL, "public.png" as CFString, 1, nil
              ) else {
            continue
        }
        CGImageDestinationAddImage(dst, image, nil)
        guard CGImageDestinationFinalize(dst) else { continue }

        var dilatePx = 0.0
        if v.usedVisionMask {
            let work = visionWorkSize(targetW: v.width, targetH: v.height)
            dilatePx = visionDilateRadius(workW: work.width, workH: work.height, dilateFrac: visionDilateFrac) / work.scale
        }
        samples.append([
            "view_index": viewIndex, "mask": name, "width": v.width, "height": v.height, "dilate_px": dilatePx
        ])
    }
    let index = try JSONSerialization.data(withJSONObject: ["schema_version": 1, "samples": samples], options: [.sortedKeys])
    try index.write(to: dir.appendingPathComponent("index.json"), options: .atomic)
    return samples.count
}

private let kMaxViewDim: Int = 16_384
private let kMaxDepthDim: Int = 4_096
private let kMaxPackedMediaBytes: Int = 512 * 1024 * 1024
private let kMaxPsNormalBufferBytes: Int = 512 * 1024 * 1024
private let kConstrainedHostRAMBytes: UInt64 = 17_716_740_096 // 16.5 GiB
private let kMaxPsWorkingSide16GB: Int = 1536
private let kTrueDepthMinMm: Float = 120.0
private let kTrueDepthMaxMm: Float = 900.0
private let kTrueDepthConfWeight: Float = 1.6

private func loadFloat32Depth(
    url: URL,
    rawWidth: Int,
    rawHeight: Int,
    exifRotate: Int,
    isTrueDepth: Bool,
    camDistToBoundsCenterMm: Float
) throws -> [Float] {
    guard rawWidth >= 1 && rawWidth <= kMaxDepthDim && rawHeight >= 1 && rawHeight <= kMaxDepthDim else {
        throw HyperMeshError.invalidManifest(
            "Depth dimensions out of allowed range 1...\(kMaxDepthDim): \(rawWidth)x\(rawHeight)"
        )
    }
    let (pixelCount, ovPixels) = rawWidth.multipliedReportingOverflow(by: rawHeight)
    let (expectedBytes, ovBytes) = pixelCount.multipliedReportingOverflow(by: MemoryLayout<Float>.size)
    guard !ovPixels && !ovBytes && expectedBytes > 0 && expectedBytes <= kMaxPackedMediaBytes else {
        throw HyperMeshError.invalidManifest("Depth buffer byte size overflow for \(rawWidth)x\(rawHeight)")
    }
    var st = stat()
    guard lstat(url.path, &st) == 0, (st.st_mode & S_IFMT) == S_IFREG else {
        throw HyperMeshError.invalidManifest("Depth file is missing or not a regular file: \(url.lastPathComponent)")
    }
    guard Int64(st.st_size) == Int64(expectedBytes) else {
        throw HyperMeshError.invalidManifest(
            "Depth buffer size mismatch for \(url.lastPathComponent): got \(st.st_size), expected \(expectedBytes)"
        )
    }
    let data = try Data(contentsOf: url)
    guard data.count == expectedBytes else {
        throw HyperMeshError.invalidManifest(
            "Depth buffer size mismatch for \(url.lastPathComponent): got \(data.count), expected \(expectedBytes)"
        )
    }
    var values = [Float](repeating: 0, count: pixelCount)
    _ = values.withUnsafeMutableBytes { dst in
        data.copyBytes(to: dst)
    }
    // Auto-detect meters vs mm: if median finite positive depth < 15 while camera distance > 50 mm, convert m -> mm
    var sampleVals: [Float] = []
    sampleVals.reserveCapacity(256)
    let strideStep = max(1, values.count / 256)
    for i in stride(from: 0, to: values.count, by: strideStep) {
        let v = values[i]
        if v.isFinite && v > 1e-4 {
            sampleVals.append(v)
        }
    }
    if !sampleVals.isEmpty {
        sampleVals.sort()
        let med = sampleVals[sampleVals.count / 2]
        if med < 15.0 && camDistToBoundsCenterMm > 50.0 {
            for i in 0..<values.count {
                if values[i].isFinite && values[i] > 0 {
                    values[i] *= 1000.0
                }
            }
        }
    }
    if isTrueDepth {
        // Contract W3-D: clamp TrueDepth IR depth strictly to [120, 900] mm
        for i in 0..<values.count {
            let v = values[i]
            if !v.isFinite || v < kTrueDepthMinMm || v > kTrueDepthMaxMm {
                values[i] = 0.0
            }
        }
    }
    values = rotateFloat32DepthExif(values, width: rawWidth, height: rawHeight, orientation: exifRotate)
    let swaps = (5...8).contains(exifRotate)
    let effW = swaps ? rawHeight : rawWidth
    let effH = swaps ? rawWidth : rawHeight
    return bilateralMedianFilterDepth(values, width: effW, height: effH, sigmaD: 3.0)
}

/// Load a float32 HxWx3 world-space normal sidecar (`normal_bin_path`) with strict lstat regular-file
/// and exact byte-size checks, resampling cleanly to `(targetW, targetH)` into a SIMD4<Float> slice.
private func loadWorldNormalSidecarInto(
    url: URL,
    srcWidth: Int,
    srcHeight: Int,
    targetW: Int,
    targetH: Int,
    destPtr: UnsafeMutablePointer<SIMD4<Float>>
) throws {
    guard srcWidth >= 1 && srcWidth <= kMaxViewDim && srcHeight >= 1 && srcHeight <= kMaxViewDim else {
        throw HyperMeshError.invalidManifest(
            "normal_bin_path dimensions out of allowed range: \(srcWidth)x\(srcHeight)"
        )
    }
    let (srcPx, ovPx) = srcWidth.multipliedReportingOverflow(by: srcHeight)
    let (srcFloats, ovFl) = srcPx.multipliedReportingOverflow(by: 3)
    let (expectedBytes, ovBytes) = srcFloats.multipliedReportingOverflow(by: MemoryLayout<Float>.size)
    guard !ovPx && !ovFl && !ovBytes && expectedBytes > 0 && expectedBytes <= kMaxPsNormalBufferBytes else {
        throw HyperMeshError.invalidManifest("normal_bin_path byte size overflow for \(srcWidth)x\(srcHeight)")
    }

    var st = stat()
    guard lstat(url.path, &st) == 0, (st.st_mode & S_IFMT) == S_IFREG else {
        throw HyperMeshError.invalidManifest("normal_bin_path is missing or not a regular file: \(url.lastPathComponent)")
    }
    guard Int64(st.st_size) == Int64(expectedBytes) else {
        throw HyperMeshError.invalidManifest(
            "normal_bin_path size mismatch for \(url.lastPathComponent): got \(st.st_size), expected \(expectedBytes)"
        )
    }

    let data = try Data(contentsOf: url)
    guard data.count == expectedBytes else {
        throw HyperMeshError.invalidManifest(
            "normal_bin_path read size mismatch for \(url.lastPathComponent): got \(data.count), expected \(expectedBytes)"
        )
    }

    var rawNormals = [Float](repeating: 0, count: srcFloats)
    _ = rawNormals.withUnsafeMutableBytes { dst in
        data.copyBytes(to: dst)
    }

    rawNormals.withUnsafeBufferPointer { buf in
        for y in 0..<targetH {
            let sy = min(srcHeight - 1, max(0, Int((Double(y) + 0.5) * Double(srcHeight) / Double(targetH))))
            let dstRow = y * targetW
            let srcRow = sy * srcWidth
            for x in 0..<targetW {
                let sx = min(srcWidth - 1, max(0, Int((Double(x) + 0.5) * Double(srcWidth) / Double(targetW))))
                let base = (srcRow + sx) * 3
                let nx = buf[base]
                let ny = buf[base + 1]
                let nz = buf[base + 2]
                if nx.isFinite && ny.isFinite && nz.isFinite {
                    let v = SIMD3<Float>(nx, ny, nz)
                    let len = simd_length(v)
                    if len.isFinite && len > 1e-4 {
                        let unit = v / len
                        destPtr[dstRow + x] = SIMD4<Float>(unit.x, unit.y, unit.z, 1.0)
                        continue
                    }
                }
                destPtr[dstRow + x] = SIMD4<Float>(0, 0, 0, 0)
            }
        }
    }
}

// MARK: - HyperMesh Metal Pipeline Runner

struct HyperMeshOptions {
    let inputDir: URL
    let outputDir: URL
    let posesJsonURL: URL
    let cliVoxelSizeMm: Double?
    let liveMeshOutURL: URL?
    let visionMask: Bool
    let maskDilateFrac: Double

    init(
        inputDir: URL,
        outputDir: URL,
        posesJsonURL: URL,
        cliVoxelSizeMm: Double?,
        liveMeshOutURL: URL?,
        visionMask: Bool? = nil,
        maskDilateFrac: Double? = nil
    ) {
        self.inputDir = inputDir
        self.outputDir = outputDir
        self.posesJsonURL = posesJsonURL
        self.cliVoxelSizeMm = cliVoxelSizeMm
        self.liveMeshOutURL = liveMeshOutURL

        if let vm = visionMask, let df = maskDilateFrac {
            self.visionMask = vm
            self.maskDilateFrac = max(0.0, min(0.10, df))
            return
        }
        // Fallback: read --vision-mask / --mask-dilate from CommandLine.arguments so main.swift stays unchanged
        let args = Array(CommandLine.arguments.dropFirst())
        var parsedVisionMask = false
        var parsedDilate = 0.015
        var idx = 0
        while idx < args.count {
            if args[idx] == "--vision-mask", idx + 1 < args.count {
                let val = args[idx + 1].lowercased()
                parsedVisionMask = (val == "true" || val == "1")
                idx += 2
                continue
            }
            if args[idx] == "--mask-dilate", idx + 1 < args.count {
                if let d = Double(args[idx + 1]), d.isFinite {
                    parsedDilate = max(0.0, min(0.10, d))
                }
                idx += 2
                continue
            }
            idx += 1
        }
        self.visionMask = visionMask ?? parsedVisionMask
        self.maskDilateFrac = max(0.0, min(0.10, maskDilateFrac ?? parsedDilate))
    }
}

func runHyperMeshPipeline(opts: HyperMeshOptions) -> Int32 {
    let totalStartNs = DispatchTime.now().uptimeNanoseconds

    func msSince(_ t0: UInt64, _ t1: UInt64) -> Double {
        let ms = Double(t1 &- t0) / 1_000_000.0
        return (ms * 100.0).rounded() / 100.0
    }

    do {
        guard let device = MTLCreateSystemDefaultDevice() else {
            throw HyperMeshError.metalUnavailable("No Metal GPU device available on this host")
        }

        let tLoad0 = DispatchTime.now().uptimeNanoseconds

        // 1. Parse and validate rig_poses.json v1 (bounded <= 32 MB regular file)
        var posesStat = stat()
        guard lstat(opts.posesJsonURL.path, &posesStat) == 0,
              (posesStat.st_mode & S_IFMT) == S_IFREG else {
            throw HyperMeshError.invalidManifest("poses JSON does not exist or is not a regular file")
        }
        guard Int64(posesStat.st_size) > 0 && Int64(posesStat.st_size) <= kMaxPosesJsonBytes else {
            throw HyperMeshError.invalidManifest(
                "poses JSON size \(posesStat.st_size) bytes exceeds 32 MB limit"
            )
        }
        let manifestData = try Data(contentsOf: opts.posesJsonURL)
        let manifest = try JSONDecoder().decode(RigPosesManifest.self, from: manifestData)

        guard manifest.schema_version == 1 else {
            throw HyperMeshError.invalidManifest("Unsupported schema_version \(manifest.schema_version) (expected 1)")
        }
        guard manifest.units.lowercased() == "mm" else {
            throw HyperMeshError.invalidManifest("Unsupported units '\(manifest.units)' (expected 'mm')")
        }
        guard manifest.world_frame.lowercased() == "z_up" else {
            throw HyperMeshError.invalidManifest("Unsupported world_frame '\(manifest.world_frame)' (expected 'z_up')")
        }
        guard manifest.bounds_mm.min.count == 3, manifest.bounds_mm.max.count == 3 else {
            throw HyperMeshError.invalidManifest("bounds_mm.min and bounds_mm.max must be 3-element arrays")
        }
        var bMin = SIMD3<Float>(
            Float(manifest.bounds_mm.min[0]),
            Float(manifest.bounds_mm.min[1]),
            Float(manifest.bounds_mm.min[2])
        )
        let bMax = SIMD3<Float>(
            Float(manifest.bounds_mm.max[0]),
            Float(manifest.bounds_mm.max[1]),
            Float(manifest.bounds_mm.max[2])
        )
        guard bMin.x.isFinite && bMin.y.isFinite && bMin.z.isFinite &&
              bMax.x.isFinite && bMax.y.isFinite && bMax.z.isFinite &&
              bMax.x > bMin.x && bMax.y > bMin.y && bMax.z > bMin.z else {
            throw HyperMeshError.invalidManifest("Invalid bounds_mm extents")
        }
        guard !manifest.views.isEmpty && manifest.views.count <= kMaxHyperMeshViews else {
            throw HyperMeshError.invalidManifest(
                "views count \(manifest.views.count) out of allowed range 1...\(kMaxHyperMeshViews)"
            )
        }

        let rawVoxel = opts.cliVoxelSizeMm ?? manifest.voxel_size_mm ?? 0.25
        var voxelSizeMm = Float(max(0.15, min(1.0, rawVoxel)))

        // Cap MVS/PS working resolution per view so <= 16.5 GB RackMac stays well below 4.5 GB RSS
        let physRAM = ProcessInfo.processInfo.physicalMemory
        let isConstrained16GBHost = (physRAM <= kConstrainedHostRAMBytes)
        let baseMaxWorkingSide = isConstrained16GBHost ? 768 : 1024
        let maxPsWorkingSide = isConstrained16GBHost ? min(baseMaxWorkingSide, kMaxPsWorkingSide16GB) : baseMaxWorkingSide
        let initialThermal = ProcessInfo.processInfo.thermalState
        var viewsPerBatch = isThermalThrottled(initialThermal) ? 1 : 4
        if isThermalThrottled(initialThermal) {
            emitJSON([
                "event": "notice",
                "message": "Thermal state is \(thermalStateName(initialThermal)); throttling Metal command buffer batch size to 1 view"
            ])
        }

        let boundsCenter = (bMin + bMax) * 0.5
        var loadedViews: [LoadedView] = []
        loadedViews.reserveCapacity(manifest.views.count)
        var loadJobs: [ViewLoadJob] = []
        loadJobs.reserveCapacity(manifest.views.count)
        var totalImageBytes = 0
        var totalMaskBytes = 0
        var totalPriorDepthFloats = 0
        var anyMask = false
        var anyPriorDepth = false

        // Pass 1 (sequential): validate all view bounds, finiteness, strict relative paths, and overflow-safe offsets
        for view in manifest.views {
            guard view.width >= 1 && view.width <= kMaxViewDim && view.height >= 1 && view.height <= kMaxViewDim,
                  view.K.count == 3, view.K.allSatisfy({ $0.count == 3 }),
                  view.R_world_to_cam.count == 3, view.R_world_to_cam.allSatisfy({ $0.count == 3 }),
                  view.t_world_to_cam_mm.count == 3 else {
                throw HyperMeshError.invalidManifest("Malformed dimensions/intrinsics/extrinsics on view id \(view.id)")
            }
            if let dw = view.depth_width, (dw < 1 || dw > kMaxDepthDim) {
                throw HyperMeshError.invalidManifest("depth_width \(dw) out of range 1...\(kMaxDepthDim) on view id \(view.id)")
            }
            if let dh = view.depth_height, (dh < 1 || dh > kMaxDepthDim) {
                throw HyperMeshError.invalidManifest("depth_height \(dh) out of range 1...\(kMaxDepthDim) on view id \(view.id)")
            }
            guard view.R_world_to_cam.allSatisfy({ row in row.allSatisfy({ $0.isFinite && Float($0).isFinite }) }),
                  view.t_world_to_cam_mm.allSatisfy({ $0.isFinite && Float($0).isFinite }) else {
                throw HyperMeshError.invalidManifest("Non-finite R_world_to_cam or t_world_to_cam_mm on view id \(view.id)")
            }

            let imgURL = try resolveStrictRelativeFile(view.image_path, inside: opts.inputDir, label: "image_path")
            let maskURL: URL? = try view.mask_path.map {
                try resolveStrictRelativeFile($0, inside: opts.inputDir, label: "mask_path")
            }
            let depthURL: URL? = try view.depth_bin_path.map {
                try resolveStrictRelativeFile($0, inside: opts.inputDir, label: "depth_bin_path")
            }
            let normalBinURL: URL? = try view.normal_bin_path.map {
                try resolveStrictRelativeFile($0, inside: opts.inputDir, label: "normal_bin_path")
            }

            let normDepthSource = view.depth_source?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            let normPsGroupId: String? = {
                guard let raw = view.ps_group_id?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else {
                    return nil
                }
                return raw
            }()
            let isPsCandidate = (normPsGroupId != nil || view.led_dir_cam != nil || normalBinURL != nil)
            let effectiveMaxSide = isPsCandidate ? maxPsWorkingSide : baseMaxWorkingSide

            let maxDim = max(view.width, view.height)
            let scale: Double = maxDim > effectiveMaxSide ? (Double(effectiveMaxSide) / Double(maxDim)) : 1.0
            let w = max(16, Int((Double(view.width) * scale).rounded()))
            let h = max(16, Int((Double(view.height) * scale).rounded()))
            let sx = Double(w) / Double(view.width)
            let sy = Double(h) / Double(view.height)

            let fx = Float(view.K[0][0] * sx)
            let fy = Float(view.K[1][1] * sy)
            let cx = Float(view.K[0][2] * sx)
            let cy = Float(view.K[1][2] * sy)
            guard fx.isFinite && fy.isFinite && fx > 1.0 && fy > 1.0 && cx.isFinite && cy.isFinite else {
                throw HyperMeshError.invalidManifest("Invalid K matrix on view id \(view.id)")
            }

            let r0 = SIMD4<Float>(
                Float(view.R_world_to_cam[0][0]), Float(view.R_world_to_cam[0][1]),
                Float(view.R_world_to_cam[0][2]), Float(view.t_world_to_cam_mm[0])
            )
            let r1 = SIMD4<Float>(
                Float(view.R_world_to_cam[1][0]), Float(view.R_world_to_cam[1][1]),
                Float(view.R_world_to_cam[1][2]), Float(view.t_world_to_cam_mm[1])
            )
            let r2 = SIMD4<Float>(
                Float(view.R_world_to_cam[2][0]), Float(view.R_world_to_cam[2][1]),
                Float(view.R_world_to_cam[2][2]), Float(view.t_world_to_cam_mm[2])
            )
            let tVec = SIMD3<Float>(r0.w, r1.w, r2.w)
            // C_w = -R^T * t
            let camCenter = -SIMD3<Float>(
                r0.x * tVec.x + r1.x * tVec.y + r2.x * tVec.z,
                r0.y * tVec.x + r1.y * tVec.y + r2.y * tVec.z,
                r0.z * tVec.x + r1.z * tVec.y + r2.z * tVec.z
            )
            let r2Vec = SIMD3<Float>(r2.x, r2.y, r2.z)
            let r2Len = simd_length(r2Vec)
            guard camCenter.x.isFinite && camCenter.y.isFinite && camCenter.z.isFinite && r2Len > 1e-4 && r2Len.isFinite else {
                throw HyperMeshError.invalidManifest("Degenerate or non-finite pose on view id \(view.id)")
            }
            // Optical axis (+Z_cam in world coords) = R^T * (0,0,1) = r2.xyz
            let opticalAxis = r2Vec / r2Len

            let (viewPx, ovViewPx) = w.multipliedReportingOverflow(by: h)
            guard !ovViewPx else {
                throw HyperMeshError.invalidManifest("Working image pixel count overflow on view id \(view.id)")
            }
            let (nextImgCount, ovImgSum) = totalImageBytes.addingReportingOverflow(viewPx)
            guard !ovImgSum && nextImgCount < Int(UInt32.max) && nextImgCount <= kMaxPackedMediaBytes else {
                throw HyperMeshError.invalidManifest("Packed grayscale image buffer exceeds RAM / UInt32 offset budget")
            }
            let imgOffset = totalImageBytes
            totalImageBytes = nextImgCount

            let generateVisionMask = (maskURL == nil && opts.visionMask)
            var maskOffset = 0
            var hasMask = false
            if maskURL != nil || generateVisionMask {
                let (nextMaskCount, ovMaskSum) = totalMaskBytes.addingReportingOverflow(viewPx)
                guard !ovMaskSum && nextMaskCount < Int(UInt32.max) && nextMaskCount <= kMaxPackedMediaBytes else {
                    throw HyperMeshError.invalidManifest("Packed mask buffer exceeds RAM / UInt32 offset budget")
                }
                maskOffset = totalMaskBytes
                totalMaskBytes = nextMaskCount
                hasMask = true
                anyMask = true
            }

            var depthOffset = 0
            var rawDepthW = 0
            var rawDepthH = 0
            var effectiveDepthW = 0
            var effectiveDepthH = 0
            var depthExifRotate = 1
            var hasDepth = false
            if let dURL = depthURL {
                guard let dw = view.depth_width, let dh = view.depth_height,
                      dw >= 1 && dw <= kMaxDepthDim && dh >= 1 && dh <= kMaxDepthDim else {
                    throw HyperMeshError.invalidManifest("depth_bin_path requires valid depth_width/depth_height in 1...\(kMaxDepthDim) on view id \(view.id)")
                }
                let (dPx, ovDPx) = dw.multipliedReportingOverflow(by: dh)
                let (nextDepthCount, ovDSum) = totalPriorDepthFloats.addingReportingOverflow(dPx)
                let (nextDepthBytes, ovDBytes) = nextDepthCount.multipliedReportingOverflow(by: MemoryLayout<Float>.size)
                guard !ovDPx && !ovDSum && !ovDBytes && nextDepthCount < Int(UInt32.max) && nextDepthBytes <= kMaxPackedMediaBytes else {
                    throw HyperMeshError.invalidManifest("Packed depth buffer exceeds RAM / UInt32 offset budget")
                }
                depthOffset = totalPriorDepthFloats
                totalPriorDepthFloats = nextDepthCount
                rawDepthW = dw
                rawDepthH = dh
                // Orientations 5...8 swap width and height, so a map that already has the photo's shape was
                // turned before it got here. The shape cannot tell for 2...4, where the tag alone decides.
                let ori = readDepthSidecarOrientation(depthURL: dURL, imgURL: imgURL, inputDir: opts.inputDir)
                let swaps = (5...8).contains(ori)
                depthExifRotate = (swaps && (dw > dh) == (w > h)) ? 1 : ori
                effectiveDepthW = (5...8).contains(depthExifRotate) ? dh : dw
                effectiveDepthH = (5...8).contains(depthExifRotate) ? dw : dh
                hasDepth = true
                anyPriorDepth = true
            }

            var ledDir: SIMD3<Float>? = nil
            if let ld = view.led_dir_cam, ld.count == 3 {
                let v = SIMD3<Float>(Float(ld[0]), Float(ld[1]), Float(ld[2]))
                let len = simd_length(v)
                if len > 1e-4 && len.isFinite {
                    ledDir = v / len
                }
            }

            loadedViews.append(LoadedView(
                id: view.id,
                width: w,
                height: h,
                k: SIMD4<Float>(fx, fy, cx, cy),
                r0: r0,
                r1: r1,
                r2: r2,
                camCenter: camCenter,
                opticalAxisW: opticalAxis,
                imageOffset: imgOffset,
                maskOffset: maskOffset,
                hasMask: hasMask,
                usedVisionMask: generateVisionMask,
                depthOffset: depthOffset,
                depthWidth: effectiveDepthW,
                depthHeight: effectiveDepthH,
                hasDepth: hasDepth,
                depthSource: normDepthSource,
                ledDirCam: ledDir,
                psGroupId: normPsGroupId,
                ledMask: view.led_mask,
                normalBinURL: normalBinURL,
                srcWidth: view.width,
                srcHeight: view.height
            ))
            loadJobs.append(ViewLoadJob(
                imgURL: imgURL,
                maskURL: maskURL,
                generateVisionMask: generateVisionMask,
                maskDilateFrac: opts.maskDilateFrac,
                depthURL: depthURL,
                srcW: view.width,
                srcH: view.height,
                targetW: w,
                targetH: h,
                imageOffset: imgOffset,
                maskOffset: maskOffset,
                depthOffset: depthOffset,
                rawDepthW: rawDepthW,
                rawDepthH: rawDepthH,
                effectiveDepthW: effectiveDepthW,
                effectiveDepthH: effectiveDepthH,
                depthExifRotate: depthExifRotate,
                isTrueDepth: (normDepthSource == "truedepth"),
                camDistToBoundsCenterMm: simd_length(camCenter - boundsCenter)
            ))
        }

        // Allocate shared unified-memory Metal buffers once and decode directly into disjoint view slices
        guard let imagesBuf = device.makeBuffer(
                  length: max(1, totalImageBytes),
                  options: .storageModeShared
              ),
              let masksBuf = device.makeBuffer(
                  length: max(1, totalMaskBytes),
                  options: .storageModeShared
              ),
              let priorDepthBuf = device.makeBuffer(
                  length: max(4, totalPriorDepthFloats * MemoryLayout<Float>.size),
                  options: .storageModeShared
              ) else {
            throw HyperMeshError.metalBuildFailed("Failed to allocate shared Metal view buffers")
        }
        if totalMaskBytes == 0 {
            memset(masksBuf.contents(), 0, 1)
        }
        if totalPriorDepthFloats == 0 {
            memset(priorDepthBuf.contents(), 0, 4)
        }

        // Pass 2 (bounded parallel across recommendedWorkerCount: 3 on <=16 GB, 4 on >=24 GB, 1 when thermally throttled)
        let loadWorkers = recommendedWorkerCount(physicalMemoryBytes: physRAM, thermalState: initialThermal)
        let imgPtrWrap = UncheckedRawPtr(base: imagesBuf.contents())
        let maskPtrWrap = UncheckedRawPtr(base: masksBuf.contents())
        let depthPtrWrap = UncheckedRawPtr(base: priorDepthBuf.contents())

        final class LoadWorkCoordinator: @unchecked Sendable {
            private let lock = NSLock()
            private var nextIndex: Int = 0
            private var firstErr: Error?
            private var visionApplied: Int = 0
            private var neutralMaskViews = Set<Int>()
            private var depthRotated: Int = 0
            let totalCount: Int

            init(totalCount: Int) {
                self.totalCount = totalCount
            }

            func nextJobIndex() -> Int? {
                lock.lock()
                defer { lock.unlock() }
                if firstErr != nil || nextIndex >= totalCount {
                    return nil
                }
                let idx = nextIndex
                nextIndex += 1
                return idx
            }

            func recordError(_ err: Error) {
                lock.lock()
                if firstErr == nil { firstErr = err }
                lock.unlock()
            }

            func recordStats(viewIndex: Int, visionOk: Bool?, depthWasRotated: Bool) {
                lock.lock()
                if let ok = visionOk {
                    if ok { visionApplied += 1 } else { neutralMaskViews.insert(viewIndex) }
                }
                if depthWasRotated { depthRotated += 1 }
                lock.unlock()
            }

            func snapshot() -> (error: Error?, visionApplied: Int, neutralMaskViews: Set<Int>, depthRotated: Int) {
                lock.lock()
                defer { lock.unlock() }
                return (firstErr, visionApplied, neutralMaskViews, depthRotated)
            }
        }

        let coordinator = LoadWorkCoordinator(totalCount: loadJobs.count)
        let grp = DispatchGroup()
        let queue = DispatchQueue.global(qos: .userInitiated)
        let workerPoolCount = max(1, min(loadWorkers, loadJobs.count))
        let jobsImmutable = loadJobs

        for _ in 0..<workerPoolCount {
            grp.enter()
            queue.async {
                defer { grp.leave() }
                let workerCIContext = CIContext(options: [
                    .useSoftwareRenderer: false,
                    .cacheIntermediates: false
                ])
                var processed = 0
                while let idx = coordinator.nextJobIndex() {
                    let job = jobsImmutable[idx]
                    autoreleasepool {
                        do {
                            let cgImg = try decodeWorkingCGImage(
                                url: job.imgURL,
                                srcW: job.srcW,
                                srcH: job.srcH,
                                targetW: job.targetW,
                                targetH: job.targetH
                            )
                            try rasterizeGrayscaleUInt8Into(
                                cgImage: cgImg,
                                urlName: job.imgURL.lastPathComponent,
                                targetW: job.targetW,
                                targetH: job.targetH,
                                destPtr: imgPtrWrap.base.advanced(by: job.imageOffset)
                            )

                            var visionResult: Bool? = nil
                            if let mURL = job.maskURL {
                                try decodeGrayscaleUInt8Into(
                                    url: mURL,
                                    srcW: job.srcW,
                                    srcH: job.srcH,
                                    targetW: job.targetW,
                                    targetH: job.targetH,
                                    destPtr: maskPtrWrap.base.advanced(by: job.maskOffset)
                                )
                            } else if job.generateVisionMask {
                                visionResult = generateVisionMaskInto(
                                    cgImage: cgImg,
                                    targetW: job.targetW,
                                    targetH: job.targetH,
                                    dilateFrac: job.maskDilateFrac,
                                    destPtr: maskPtrWrap.base.advanced(by: job.maskOffset),
                                    ciContext: workerCIContext
                                )
                            }

                            var depthWasRotated = false
                            if let dURL = job.depthURL {
                                let dVals = try loadFloat32Depth(
                                    url: dURL,
                                    rawWidth: job.rawDepthW,
                                    rawHeight: job.rawDepthH,
                                    exifRotate: job.depthExifRotate,
                                    isTrueDepth: job.isTrueDepth,
                                    camDistToBoundsCenterMm: job.camDistToBoundsCenterMm
                                )
                                depthWasRotated = job.depthExifRotate != 1
                                let byteCount = dVals.count * MemoryLayout<Float>.size
                                dVals.withUnsafeBytes { raw in
                                    if let src = raw.baseAddress, byteCount > 0 {
                                        memcpy(
                                            depthPtrWrap.base.advanced(by: job.depthOffset * MemoryLayout<Float>.size),
                                            src,
                                            byteCount
                                        )
                                    }
                                }
                            }
                            coordinator.recordStats(viewIndex: idx, visionOk: visionResult, depthWasRotated: depthWasRotated)
                        } catch {
                            coordinator.recordError(error)
                        }
                    }
                    processed += 1
                    if processed % 16 == 0 {
                        workerCIContext.clearCaches()
                    }
                }
                workerCIContext.clearCaches()
            }
        }
        grp.wait()
        let loadSnap = coordinator.snapshot()
        if let loadErr = loadSnap.error {
            throw loadErr
        }
        let visionFallback = loadSnap.neutralMaskViews.count
        if loadSnap.visionApplied > 0 || visionFallback > 0 {
            emitJSON([
                "event": "notice",
                "message": "HyperMesh ANE Vision masking generated \(loadSnap.visionApplied)/\(loadSnap.visionApplied + visionFallback) masks (neutral fallback: \(visionFallback))"
            ])
        }
        if loadSnap.depthRotated > 0 {
            emitJSON([
                "event": "notice",
                "message": "Turned \(loadSnap.depthRotated) depth maps upright to match their photos"
            ])
        }

        // Turntable Z >= 0 base-plane safety: when world_frame == "z_up", bMin.z < 0, and ALL cameras sit above
        // the platter (camCenter.z > 0), clamp effective bMin.z = 0.0 so no solid underground slab forms below Z = 0.
        // Preserves negative Z for dual-pass / below-platter scans where any camera has camCenter.z <= 0.
        if manifest.world_frame.lowercased() == "z_up",
           bMin.z < 0.0,
           bMax.z > 0.0,
           loadedViews.allSatisfy({ $0.camCenter.z > 0.0 }) {
            emitJSON([
                "event": "notice",
                "message": "Single-pass turntable scan (all cameras z > 0); clamping bounds_mm.min.z from \(bMin.z) to 0.0 mm"
            ])
            bMin.z = 0.0
        }

        let pipelines = try HyperMeshMetalPipelines(device: device)
        let tLoad1 = DispatchTime.now().uptimeNanoseconds

        emitJSON([
            "event": "started",
            "engine": "hypermesh",
            "mode": "metal_known_pose",
            "view_count": loadedViews.count,
            "voxel_size_mm": voxelSizeMm,
            "metal_device": device.name,
            "archive_cache_hit": pipelines.archiveCacheHit,
            "views_per_batch": viewsPerBatch,
            "load_workers": loadWorkers
        ])

        // MARK: Stage 2 — Metal Visual Hull Carving
        let tHull0 = DispatchTime.now().uptimeNanoseconds

        let extents = bMax - bMin
        let maxExtent = max(extents.x, max(extents.y, extents.z))
        let hullVoxelSize = max(voxelSizeMm * 2.0, maxExtent / 120.0)
        let hullPad = hullVoxelSize * 3.0
        let hullOrigin = bMin - SIMD3<Float>(repeating: hullPad)
        let hullSpan = extents + SIMD3<Float>(repeating: hullPad * 2.0)
        let hullNx = max(8, Int(ceil(hullSpan.x / hullVoxelSize)))
        let hullNy = max(8, Int(ceil(hullSpan.y / hullVoxelSize)))
        let hullNz = max(8, Int(ceil(hullSpan.z / hullVoxelSize)))
        let (hullXY, ovHullXY) = hullNx.multipliedReportingOverflow(by: hullNy)
        let (hullCount, ovHullXYZ) = hullXY.multipliedReportingOverflow(by: hullNz)
        guard !ovHullXY && !ovHullXYZ && hullCount > 0 && hullCount <= kMaxPackedMediaBytes else {
            throw HyperMeshError.metalBuildFailed("Visual Hull grid size overflow: \(hullNx)x\(hullNy)x\(hullNz)")
        }

        guard let hullBuf = device.makeBuffer(length: hullCount, options: .storageModeShared) else {
            throw HyperMeshError.metalBuildFailed("Failed to allocate Visual Hull buffer")
        }
        // Initialize Visual Hull to 1 strictly inside [bMin, bMax] and 0 in the outer safety pad
        // so turntable floor planes (bounds_mm.min.z) are respected cleanly.
        memset(hullBuf.contents(), 0, hullCount)
        let hullInitPtr = hullBuf.contents().bindMemory(to: UInt8.self, capacity: hullCount)
        let hxMin = max(1, Int(floor((bMin.x - hullOrigin.x) / hullVoxelSize)))
        let hyMin = max(1, Int(floor((bMin.y - hullOrigin.y) / hullVoxelSize)))
        let hzMin = max(1, Int(floor((bMin.z - hullOrigin.z) / hullVoxelSize)))
        let hxMax = min(hullNx - 2, Int(ceil((bMax.x - hullOrigin.x) / hullVoxelSize)))
        let hyMax = min(hullNy - 2, Int(ceil((bMax.y - hullOrigin.y) / hullVoxelSize)))
        let hzMax = min(hullNz - 2, Int(ceil((bMax.z - hullOrigin.z) / hullVoxelSize)))
        if hxMin <= hxMax && hyMin <= hyMax && hzMin <= hzMax {
            for hz in hzMin...hzMax {
                let zOff = hz * hullNy * hullNx
                for hy in hyMin...hyMax {
                    let rowOff = zOff + hy * hullNx
                    for hx in hxMin...hxMax {
                        hullInitPtr[rowOff + hx] = 1
                    }
                }
            }
        }

        let anyVisionMask = loadedViews.contains { $0.usedVisionMask }

        // A failed Vision mask is all foreground. It says nothing about a voxel, so it must not count as a camera
        // that saw it, unless there is no real mask at all.
        let realMaskViews = loadedViews.indices.filter {
            loadedViews[$0].hasMask && !loadSnap.neutralMaskViews.contains($0)
        }
        var silhouetteSamples = 0
        do {
            silhouetteSamples = try writeSilhouetteSamples(
                views: loadedViews,
                candidates: realMaskViews,
                masks: masksBuf.contents(),
                visionDilateFrac: opts.maskDilateFrac,
                outputDir: opts.outputDir
            )
        } catch {
            emitJSON(["event": "notice", "message": "Could not save silhouette samples: \(error)"])
        }

        if anyMask {
            let maskedViews = realMaskViews.isEmpty
                ? loadedViews.filter { $0.hasMask }
                : realMaskViews.map { loadedViews[$0] }
            // With Vision masks it takes 2 background votes to carve a voxel, so one that a single camera sees can
            // never be carved and is left floating in a corner. Three cameras must see it, or all of a smaller set.
            let minVisibleViews = UInt32(min(3, maskedViews.count))
            let marginPx: Float = anyVisionMask ? 1.0 : 0.0
            let maxBgFrac: Float = anyVisionMask ? 0.08 : 0.0
            let minBgVotes: Float = anyVisionMask ? 2.0 : 1.0

            guard let bgVotesBuf = device.makeBuffer(length: hullCount, options: .storageModeShared),
                  let visVotesBuf = device.makeBuffer(length: hullCount, options: .storageModeShared) else {
                throw HyperMeshError.metalBuildFailed("Failed to allocate Visual Hull vote buffers")
            }
            memset(bgVotesBuf.contents(), 0, hullCount)
            memset(visVotesBuf.contents(), 0, hullCount)

            var batchStart = 0
            while batchStart < maskedViews.count {
                if isThermalThrottled(ProcessInfo.processInfo.thermalState) && viewsPerBatch > 1 {
                    viewsPerBatch = 1
                    emitJSON([
                        "event": "notice",
                        "message": "Thermal state elevated during Visual Hull; throttling batch size to 1"
                    ])
                }
                let batchEnd = min(batchStart + viewsPerBatch, maskedViews.count)
                let isFinalBatch: Float = (batchEnd == maskedViews.count) ? 1.0 : 0.0
                try autoreleasepool {
                    let gpuCams: [GPUVHCamera] = (batchStart..<batchEnd).map { idx in
                        let v = maskedViews[idx]
                        return GPUVHCamera(
                            k: v.k, r0: v.r0, r1: v.r1, r2: v.r2,
                            width: UInt32(v.width), height: UInt32(v.height),
                            maskOffset: UInt32(v.maskOffset), hasMask: 1
                        )
                    }
                    var params = GPUVHParams(
                        originAndVoxel: SIMD4<Float>(hullOrigin.x, hullOrigin.y, hullOrigin.z, hullVoxelSize),
                        dimsAndViews: SIMD4<UInt32>(UInt32(hullNx), UInt32(hullNy), UInt32(hullNz), UInt32(gpuCams.count)),
                        flags: SIMD4<Float>(marginPx, maxBgFrac, minBgVotes, isFinalBatch),
                        votes: SIMD4<UInt32>(minVisibleViews, 0, 0, 0)
                    )
                    guard let camBuf = device.makeBuffer(
                              bytes: gpuCams,
                              length: gpuCams.count * MemoryLayout<GPUVHCamera>.stride,
                              options: .storageModeShared
                          ),
                          let cmdBuf = pipelines.commandQueue.makeCommandBuffer(),
                          let enc = cmdBuf.makeComputeCommandEncoder() else {
                        throw HyperMeshError.metalBuildFailed("Failed to create Visual Hull command encoder")
                    }
                    enc.setComputePipelineState(pipelines.carveVisualHull)
                    enc.setBuffer(hullBuf, offset: 0, index: 0)
                    enc.setBuffer(camBuf, offset: 0, index: 1)
                    enc.setBuffer(masksBuf, offset: 0, index: 2)
                    enc.setBytes(&params, length: MemoryLayout<GPUVHParams>.stride, index: 3)
                    enc.setBuffer(bgVotesBuf, offset: 0, index: 4)
                    enc.setBuffer(visVotesBuf, offset: 0, index: 5)

                    let tg = MTLSize(width: 8, height: 8, depth: 4)
                    let grid = MTLSize(width: hullNx, height: hullNy, depth: hullNz)
                    enc.dispatchThreads(grid, threadsPerThreadgroup: tg)
                    enc.endEncoding()
                    cmdBuf.commit()
                    cmdBuf.waitUntilCompleted()
                    if let err = cmdBuf.error {
                        throw HyperMeshError.metalBuildFailed("Visual Hull GPU error: \(err)")
                    }
                }
                batchStart = batchEnd
            }
        }

        // Optional live OSMB preview straight from Visual Hull
        if let liveOutURL = opts.liveMeshOutURL {
            let hullPtr = hullBuf.contents().bindMemory(to: UInt8.self, capacity: hullCount)
            let hullMesh = extractVisualHullPreviewMesh(
                occupancy: UnsafeBufferPointer(start: hullPtr, count: hullCount),
                originMm: hullOrigin,
                voxelSizeMm: hullVoxelSize,
                nx: hullNx,
                ny: hullNy,
                nz: hullNz
            )
            if !hullMesh.triangles.isEmpty {
                try writeOSMBv1(mesh: hullMesh, to: liveOutURL)
                emitJSON([
                    "event": "live_mesh_ready",
                    "path": liveOutURL.path,
                    "vertex_count": hullMesh.vertices.count,
                    "triangle_count": hullMesh.triangles.count
                ])
            }
        }
        let tHull1 = DispatchTime.now().uptimeNanoseconds

        emitJSON(["event": "progress", "fraction": 0.25])

        // MARK: Stage 3 — Metal Narrow-Band PatchMatch MVS + Optional 4-LED Photometric Stereo
        let tMvs0 = DispatchTime.now().uptimeNanoseconds

        // Precompute output offsets for per-view MVS depth & confidence buffers
        var viewPixelOffsets: [Int] = []
        viewPixelOffsets.reserveCapacity(loadedViews.count)
        var totalViewPixels = 0
        for v in loadedViews {
            viewPixelOffsets.append(totalViewPixels)
            totalViewPixels += v.width * v.height
        }

        // Build flat PMView descriptor table (including mvsOffset for cross-view geometric consistency)
        let pmViews: [GPUPMView] = loadedViews.enumerated().map { (vi, v) in
            GPUPMView(
                k: v.k, r0: v.r0, r1: v.r1, r2: v.r2,
                camCenter: SIMD4<Float>(v.camCenter.x, v.camCenter.y, v.camCenter.z, 0),
                width: UInt32(v.width), height: UInt32(v.height),
                imageOffset: UInt32(v.imageOffset),
                maskOffset: UInt32(v.maskOffset),
                hasMask: v.hasMask ? 1 : 0,
                depthOffset: UInt32(v.depthOffset),
                depthWidth: UInt32(v.depthWidth),
                depthHeight: UInt32(v.depthHeight),
                hasDepth: v.hasDepth ? 1 : 0,
                mvsOffset: UInt32(viewPixelOffsets[vi])
            )
        }
        guard let pmViewsBuf = device.makeBuffer(
            bytes: pmViews,
            length: pmViews.count * MemoryLayout<GPUPMView>.stride,
            options: .storageModeShared
        ) else {
            throw HyperMeshError.metalBuildFailed("Failed to allocate PMView buffer")
        }

        guard let rawMvsDepthBuf = device.makeBuffer(
                  length: max(4, totalViewPixels * MemoryLayout<Float>.size),
                  options: .storageModeShared
              ),
              let rawMvsConfBuf = device.makeBuffer(
                  length: max(4, totalViewPixels * MemoryLayout<Float>.size),
                  options: .storageModeShared
              ),
              let mvsDepthBuf = device.makeBuffer(
                  length: max(4, totalViewPixels * MemoryLayout<Float>.size),
                  options: .storageModeShared
              ),
              let mvsConfBuf = device.makeBuffer(
                  length: max(4, totalViewPixels * MemoryLayout<Float>.size),
                  options: .storageModeShared
              ) else {
            throw HyperMeshError.metalBuildFailed("Failed to allocate MVS depth/conf buffers")
        }

        // Select up to 4 nearest neighboring views with 5..55 deg optical-axis separation per reference view
        func pickNeighbors(for refIdx: Int) -> [UInt32] {
            let ref = loadedViews[refIdx]
            var scored: [(idx: Int, dist: Float)] = []
            for j in 0..<loadedViews.count where j != refIdx {
                let other = loadedViews[j]
                let cosA = max(-1.0 as Float, min(1.0 as Float, simd_dot(ref.opticalAxisW, other.opticalAxisW)))
                let angDeg = acos(cosA) * (180.0 / Float.pi)
                let dist = simd_length(ref.camCenter - other.camCenter)
                if angDeg >= 4.0 && angDeg <= 60.0 && dist > 1.0 {
                    scored.append((j, angDeg))
                }
            }
            scored.sort { $0.dist < $1.dist }
            return scored.prefix(4).map { UInt32($0.idx) }
        }

        // Widen search band to >= 4.5 mm so 1.5 mm noisy LiDAR priors always keep true surface in MVS band
        let lidarBandMm: Float = max(4.5, voxelSizeMm * 8.0)
        let consistencyTolMm: Float = max(1.5, voxelSizeMm * 5.0)
        var allViewParams: [GPUPMParams] = []
        allViewParams.reserveCapacity(loadedViews.count)
        for vi in 0..<loadedViews.count {
            let nbrs = pickNeighbors(for: vi)
            var nVec = SIMD4<UInt32>(0, 0, 0, 0)
            for k in 0..<nbrs.count { nVec[k] = nbrs[k] }
            allViewParams.append(GPUPMParams(
                hullOriginAndVoxel: SIMD4<Float>(hullOrigin.x, hullOrigin.y, hullOrigin.z, hullVoxelSize),
                hullDimsAndRef: SIMD4<UInt32>(UInt32(hullNx), UInt32(hullNy), UInt32(hullNz), UInt32(vi)),
                neighborIndices: nVec,
                configU: SIMD4<UInt32>(UInt32(nbrs.count), 64, anyMask ? 1 : 0, 0),
                configF: SIMD4<Float>(lidarBandMm, 0.65, consistencyTolMm, 0)
            ))
        }

        var vBatch = 0
        while vBatch < loadedViews.count {
            if isThermalThrottled(ProcessInfo.processInfo.thermalState) && viewsPerBatch > 1 {
                viewsPerBatch = 1
                emitJSON([
                    "event": "notice",
                    "message": "Thermal state elevated during PatchMatch MVS; throttling batch size to 1"
                ])
            }
            let vEnd = min(vBatch + viewsPerBatch, loadedViews.count)
            try autoreleasepool {
                guard let cmdBuf = pipelines.commandQueue.makeCommandBuffer(),
                      let enc = cmdBuf.makeComputeCommandEncoder() else {
                    throw HyperMeshError.metalBuildFailed("Failed to create MVS command buffer")
                }
                enc.setComputePipelineState(pipelines.patchMatchMVS)
                enc.setBuffer(pmViewsBuf, offset: 0, index: 0)
                enc.setBuffer(imagesBuf, offset: 0, index: 1)
                enc.setBuffer(masksBuf, offset: 0, index: 2)
                enc.setBuffer(priorDepthBuf, offset: 0, index: 3)
                enc.setBuffer(hullBuf, offset: 0, index: 4)

                var batchParams: [(vi: Int, params: GPUPMParams)] = []
                batchParams.reserveCapacity(vEnd - vBatch)

                for vi in vBatch..<vEnd {
                    let v = loadedViews[vi]
                    var params = allViewParams[vi]
                    batchParams.append((vi, params))
                    let byteOff = viewPixelOffsets[vi] * MemoryLayout<Float>.size
                    enc.setBuffer(rawMvsDepthBuf, offset: byteOff, index: 5)
                    enc.setBuffer(rawMvsConfBuf, offset: byteOff, index: 6)
                    enc.setBytes(&params, length: MemoryLayout<GPUPMParams>.stride, index: 7)

                    let tg = MTLSize(width: 16, height: 16, depth: 1)
                    let grid = MTLSize(width: v.width, height: v.height, depth: 1)
                    enc.dispatchThreads(grid, threadsPerThreadgroup: tg)
                }
                enc.endEncoding()

                // 2 passes of lightweight Metal spatial depth propagation on pure-MVS views (ping-pong raw -> mvs -> raw)
                // so low-texture matte flat tops reconstruct accurately without any fake zHullFront cone-cap pinning.
                let pureMvsItems = batchParams.filter { !loadedViews[$0.vi].hasDepth }
                if !pureMvsItems.isEmpty {
                    for passIdx in 0..<2 {
                        guard let pEnc = cmdBuf.makeComputeCommandEncoder() else {
                            throw HyperMeshError.metalBuildFailed("Failed to create MVS propagation encoder")
                        }
                        let srcD = (passIdx == 0) ? rawMvsDepthBuf : mvsDepthBuf
                        let srcC = (passIdx == 0) ? rawMvsConfBuf : mvsConfBuf
                        let dstD = (passIdx == 0) ? mvsDepthBuf : rawMvsDepthBuf
                        let dstC = (passIdx == 0) ? mvsConfBuf : rawMvsConfBuf
                        pEnc.setComputePipelineState(pipelines.mvsPropagateDepth)
                        pEnc.setBuffer(pmViewsBuf, offset: 0, index: 0)
                        pEnc.setBuffer(imagesBuf, offset: 0, index: 1)
                        pEnc.setBuffer(masksBuf, offset: 0, index: 2)
                        for item in pureMvsItems {
                            let v = loadedViews[item.vi]
                            let byteOff = viewPixelOffsets[item.vi] * MemoryLayout<Float>.size
                            var params = item.params
                            pEnc.setBuffer(srcD, offset: byteOff, index: 3)
                            pEnc.setBuffer(srcC, offset: byteOff, index: 4)
                            pEnc.setBuffer(dstD, offset: byteOff, index: 5)
                            pEnc.setBuffer(dstC, offset: byteOff, index: 6)
                            pEnc.setBytes(&params, length: MemoryLayout<GPUPMParams>.stride, index: 7)
                            pEnc.dispatchThreads(
                                MTLSize(width: v.width, height: v.height, depth: 1),
                                threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1)
                            )
                        }
                        pEnc.endEncoding()
                    }
                }

                // Run 3x3 spatial median filter in the same paced command buffer to suppress MVS speckles
                if let fEnc = cmdBuf.makeComputeCommandEncoder() {
                    fEnc.setComputePipelineState(pipelines.mvsMedianFilter)
                    for vi in vBatch..<vEnd {
                        let v = loadedViews[vi]
                        let byteOff = viewPixelOffsets[vi] * MemoryLayout<Float>.size
                        var fParams = GPUPMFilterParams(dimsAndPad: SIMD4<UInt32>(UInt32(v.width), UInt32(v.height), 0, 0))
                        fEnc.setBuffer(rawMvsDepthBuf, offset: byteOff, index: 0)
                        fEnc.setBuffer(rawMvsConfBuf, offset: byteOff, index: 1)
                        fEnc.setBuffer(mvsDepthBuf, offset: byteOff, index: 2)
                        fEnc.setBuffer(mvsConfBuf, offset: byteOff, index: 3)
                        fEnc.setBytes(&fParams, length: MemoryLayout<GPUPMFilterParams>.stride, index: 4)
                        fEnc.dispatchThreads(
                            MTLSize(width: v.width, height: v.height, depth: 1),
                            threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1)
                        )
                    }
                    fEnc.endEncoding()
                }
                cmdBuf.commit()
                cmdBuf.waitUntilCompleted()
                if let err = cmdBuf.error {
                    throw HyperMeshError.metalBuildFailed("PatchMatch MVS GPU error: \(err)")
                }
            }
            vBatch = vEnd
        }

        // 1-pass multi-view 3D geometric consistency filter for pure-MVS views (!hasDepth)
        // Runs after all views finish MVS + propagation + median filter so neighbor depths are populated.
        let pureMvsIndices = (0..<loadedViews.count).filter { !loadedViews[$0].hasDepth }
        var finalMvsDepthBuf = mvsDepthBuf
        var finalMvsConfBuf = mvsConfBuf
        if !pureMvsIndices.isEmpty {
            // Preserve any depth-prior views in mixed datasets before writing filtered pure-MVS views into rawMvs*Buf
            for vi in 0..<loadedViews.count where loadedViews[vi].hasDepth {
                let v = loadedViews[vi]
                let byteOff = viewPixelOffsets[vi] * MemoryLayout<Float>.size
                let byteLen = v.width * v.height * MemoryLayout<Float>.size
                memcpy(rawMvsDepthBuf.contents().advanced(by: byteOff), mvsDepthBuf.contents().advanced(by: byteOff), byteLen)
                memcpy(rawMvsConfBuf.contents().advanced(by: byteOff), mvsConfBuf.contents().advanced(by: byteOff), byteLen)
            }
            var gBatch = 0
            while gBatch < pureMvsIndices.count {
                if isThermalThrottled(ProcessInfo.processInfo.thermalState) && viewsPerBatch > 1 {
                    viewsPerBatch = 1
                    emitJSON([
                        "event": "notice",
                        "message": "Thermal state elevated during MVS geometric consistency; throttling batch size to 1"
                    ])
                }
                let gEnd = min(gBatch + viewsPerBatch, pureMvsIndices.count)
                try autoreleasepool {
                    guard let cmdBuf = pipelines.commandQueue.makeCommandBuffer(),
                          let gEnc = cmdBuf.makeComputeCommandEncoder() else {
                        throw HyperMeshError.metalBuildFailed("Failed to create MVS geometric consistency encoder")
                    }
                    gEnc.setComputePipelineState(pipelines.mvsGeometricConsistency)
                    gEnc.setBuffer(pmViewsBuf, offset: 0, index: 0)
                    gEnc.setBuffer(mvsDepthBuf, offset: 0, index: 1)
                    gEnc.setBuffer(mvsConfBuf, offset: 0, index: 2)
                    for idx in gBatch..<gEnd {
                        let vi = pureMvsIndices[idx]
                        let v = loadedViews[vi]
                        let byteOff = viewPixelOffsets[vi] * MemoryLayout<Float>.size
                        var params = allViewParams[vi]
                        gEnc.setBuffer(rawMvsDepthBuf, offset: byteOff, index: 3)
                        gEnc.setBuffer(rawMvsConfBuf, offset: byteOff, index: 4)
                        gEnc.setBytes(&params, length: MemoryLayout<GPUPMParams>.stride, index: 5)
                        gEnc.dispatchThreads(
                            MTLSize(width: v.width, height: v.height, depth: 1),
                            threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1)
                        )
                    }
                    gEnc.endEncoding()
                    cmdBuf.commit()
                    cmdBuf.waitUntilCompleted()
                    if let err = cmdBuf.error {
                        throw HyperMeshError.metalBuildFailed("MVS geometric consistency GPU error: \(err)")
                    }
                }
                gBatch = gEnd
            }
            finalMvsDepthBuf = rawMvsDepthBuf
            finalMvsConfBuf = rawMvsConfBuf
        }

        // Optional 4-LED Photometric Stereo normal pass + optional precomputed normal_bin_path sidecars
        // Contract W3-D: group PS views by explicit `ps_group_id` first, then fallback to pose proximity,
        // and enforce a strict <= 512 MB PS normal buffer cap.
        var psGroups: [[Int]] = []
        var usedInPs = Set<Int>()

        // Pass A: Explicit `ps_group_id` grouping
        var explicitGroupOrder: [String] = []
        var explicitGroupsById: [String: [Int]] = [:]
        for i in 0..<loadedViews.count {
            let v = loadedViews[i]
            guard v.normalBinURL == nil, v.ledDirCam != nil, let gid = v.psGroupId else { continue }
            if explicitGroupsById[gid] == nil {
                explicitGroupOrder.append(gid)
                explicitGroupsById[gid] = [i]
            } else if let leadIdx = explicitGroupsById[gid]?.first {
                let lead = loadedViews[leadIdx]
                if v.width == lead.width && v.height == lead.height {
                    explicitGroupsById[gid]?.append(i)
                }
            }
        }
        for gid in explicitGroupOrder {
            if let grp = explicitGroupsById[gid], grp.count >= 3 {
                let capped = Array(grp.prefix(8))
                psGroups.append(capped)
                for idx in capped { usedInPs.insert(idx) }
            }
        }

        // Pass B: Pose-proximity fallback for legacy views with led_dir_cam but no ps_group_id
        for i in 0..<loadedViews.count {
            if usedInPs.contains(i) || loadedViews[i].normalBinURL != nil || loadedViews[i].ledDirCam == nil { continue }
            var grp = [i]
            for j in (i + 1)..<loadedViews.count {
                if usedInPs.contains(j) || loadedViews[j].normalBinURL != nil || loadedViews[j].ledDirCam == nil { continue }
                let a = loadedViews[i]
                let b = loadedViews[j]
                if a.width == b.width && a.height == b.height &&
                   simd_length(a.camCenter - b.camCenter) < 0.5 &&
                   simd_dot(a.opticalAxisW, b.opticalAxisW) > 0.9999 {
                    grp.append(j)
                }
            }
            if grp.count >= 3 {
                let capped = Array(grp.prefix(8))
                psGroups.append(capped)
                for idx in capped { usedInPs.insert(idx) }
            }
        }

        // Allocate PS + sidecar normal offsets strictly within the 512 MB cap
        let maxPsNormalPixels = kMaxPsNormalBufferBytes / MemoryLayout<SIMD4<Float>>.stride
        var viewNormalOffset: [Int: Int] = [:]
        var admittedPsGroups: [[Int]] = []
        var sidecarNormalViews: [(viewIdx: Int, offset: Int, url: URL)] = []
        var psNormalTotalPixels = 0
        var psNormalCapHit = false

        for grp in psGroups {
            let lead = loadedViews[grp[0]]
            let (grpPx, ovPx) = lead.width.multipliedReportingOverflow(by: lead.height)
            let (nextTotal, ovSum) = psNormalTotalPixels.addingReportingOverflow(grpPx)
            if ovPx || ovSum || nextTotal > maxPsNormalPixels || nextTotal >= Int(UInt32.max) {
                psNormalCapHit = true
                continue
            }
            for vi in grp { viewNormalOffset[vi] = psNormalTotalPixels }
            admittedPsGroups.append(grp)
            psNormalTotalPixels = nextTotal
        }

        for vi in 0..<loadedViews.count {
            guard let nURL = loadedViews[vi].normalBinURL else { continue }
            let v = loadedViews[vi]
            let (vPx, ovPx) = v.width.multipliedReportingOverflow(by: v.height)
            let (nextTotal, ovSum) = psNormalTotalPixels.addingReportingOverflow(vPx)
            if ovPx || ovSum || nextTotal > maxPsNormalPixels || nextTotal >= Int(UInt32.max) {
                psNormalCapHit = true
                continue
            }
            viewNormalOffset[vi] = psNormalTotalPixels
            sidecarNormalViews.append((viewIdx: vi, offset: psNormalTotalPixels, url: nURL))
            psNormalTotalPixels = nextTotal
        }

        if psNormalCapHit {
            emitJSON([
                "event": "notice",
                "message": "PS normal buffer reached 512 MB RAM cap; skipped excess normal maps safely"
            ])
        }

        let psNormalByteLength = max(16, psNormalTotalPixels * MemoryLayout<SIMD4<Float>>.stride)
        guard psNormalByteLength <= kMaxPsNormalBufferBytes,
              let psNormalsBuf = device.makeBuffer(
                  length: psNormalByteLength,
                  options: .storageModeShared
              ) else {
            throw HyperMeshError.metalBuildFailed("Failed to allocate Photometric Stereo normals buffer")
        }
        if psNormalTotalPixels == 0 {
            memset(psNormalsBuf.contents(), 0, 16)
        }

        // Load any explicit `normal_bin_path` sidecars directly into their disjoint psNormalsBuf slices
        if !sidecarNormalViews.isEmpty {
            let psNormalsBase = psNormalsBuf.contents().bindMemory(to: SIMD4<Float>.self, capacity: max(1, psNormalTotalPixels))
            for item in sidecarNormalViews {
                let v = loadedViews[item.viewIdx]
                try loadWorldNormalSidecarInto(
                    url: item.url,
                    srcWidth: v.srcWidth,
                    srcHeight: v.srcHeight,
                    targetW: v.width,
                    targetH: v.height,
                    destPtr: psNormalsBase.advanced(by: item.offset)
                )
            }
        }

        if !admittedPsGroups.isEmpty {
            var psBatch = 0
            while psBatch < admittedPsGroups.count {
                if isThermalThrottled(ProcessInfo.processInfo.thermalState) && viewsPerBatch > 1 {
                    viewsPerBatch = 1
                    emitJSON([
                        "event": "notice",
                        "message": "Thermal state elevated during Photometric Stereo; throttling batch size to 1"
                    ])
                }
                let psEnd = min(psBatch + viewsPerBatch, admittedPsGroups.count)
                try autoreleasepool {
                    guard let cmdBuf = pipelines.commandQueue.makeCommandBuffer(),
                          let enc = cmdBuf.makeComputeCommandEncoder() else {
                        throw HyperMeshError.metalBuildFailed("Failed to create Photometric Stereo command encoder")
                    }
                    enc.setComputePipelineState(pipelines.solvePhotometricStereo)
                    enc.setBuffer(imagesBuf, offset: 0, index: 0)
                    enc.setBuffer(masksBuf, offset: 0, index: 1)

                    for gi in psBatch..<psEnd {
                        let grp = admittedPsGroups[gi]
                        let lead = loadedViews[grp[0]]
                        var off0 = SIMD4<UInt32>(0, 0, 0, 0)
                        var off1 = SIMD4<UInt32>(0, 0, 0, 0)
                        var lDirs = [SIMD4<Float>](repeating: SIMD4<Float>(0, 0, -1, 0), count: 8)
                        for (k, vi) in grp.enumerated() where k < 8 {
                            if k < 4 { off0[k] = UInt32(loadedViews[vi].imageOffset) }
                            else { off1[k - 4] = UInt32(loadedViews[vi].imageOffset) }
                            if let ld = loadedViews[vi].ledDirCam {
                                lDirs[k] = SIMD4<Float>(ld.x, ld.y, ld.z, 0)
                            }
                        }
                        var params = GPUPSParams(
                            dimsAndCount: SIMD4<UInt32>(
                                UInt32(lead.width), UInt32(lead.height), UInt32(grp.count), lead.hasMask ? 1 : 0
                            ),
                            maskAndPad: SIMD4<UInt32>(UInt32(lead.maskOffset), 0, 0, 0),
                            imageOffsets0: off0,
                            imageOffsets1: off1,
                            lightDirs: (
                                lDirs[0], lDirs[1], lDirs[2], lDirs[3],
                                lDirs[4], lDirs[5], lDirs[6], lDirs[7]
                            ),
                            r0: lead.r0, r1: lead.r1, r2: lead.r2
                        )
                        let outOff = (viewNormalOffset[grp[0]] ?? 0) * MemoryLayout<SIMD4<Float>>.stride
                        enc.setBuffer(psNormalsBuf, offset: outOff, index: 2)
                        enc.setBytes(&params, length: MemoryLayout<GPUPSParams>.stride, index: 3)
                        let tg = MTLSize(width: 16, height: 16, depth: 1)
                        let grid = MTLSize(width: lead.width, height: lead.height, depth: 1)
                        enc.dispatchThreads(grid, threadsPerThreadgroup: tg)
                    }
                    enc.endEncoding()
                    cmdBuf.commit()
                    cmdBuf.waitUntilCompleted()
                    if let err = cmdBuf.error {
                        throw HyperMeshError.metalBuildFailed("Photometric Stereo GPU error: \(err)")
                    }
                }
                psBatch = psEnd
            }
        }
        let tMvs1 = DispatchTime.now().uptimeNanoseconds

        emitJSON(["event": "progress", "fraction": 0.65])

        // MARK: Stage 4 — Sparse Active-Block TSDF Fusion + Hermite Dual Contouring
        let tTsdf0 = DispatchTime.now().uptimeNanoseconds

        // Activate ONLY 8^3 blocks overlapping the Visual Hull surface shell, strictly enforcing
        // maxActiveBlocks across BOTH initial surface classification and neighbor promotion
        // (coarsening voxelSizeMm up to 1.0 mm or failing cleanly so 16 GB RackMac stays <= 5.5 GB RSS).
        let hullPtr = hullBuf.contents().bindMemory(to: UInt8.self, capacity: hullCount)
        @inline(__always)
        func sampleHullOcc(_ pw: SIMD3<Float>) -> Bool {
            let g = (pw - hullOrigin) / hullVoxelSize
            let ix = Int(floor(g.x))
            let iy = Int(floor(g.y))
            let iz = Int(floor(g.z))
            if ix < 0 || iy < 0 || iz < 0 || ix >= hullNx || iy >= hullNy || iz >= hullNz {
                return false
            }
            return hullPtr[(iz * hullNy + iy) * hullNx + ix] != 0
        }

        let maxActiveBlocks = (physRAM >= 24 * 1024 * 1024 * 1024) ? 160_000 : 80_000
        let maxVirtualBlocks = 8_000_000
        var tsdfOrigin = bMin
        var bxCount = 2
        var byCount = 2
        var bzCount = 2
        var blockTable: [UInt32] = []
        var activeBlockCoords: [SIMD3<Int>] = []
        var gpuBlockCoords: [GPUTSDFBlockCoord] = []

        while true {
            let tsdfPad = max(voxelSizeMm * 4.0, hullVoxelSize * 2.0)
            tsdfOrigin = bMin - SIMD3<Float>(repeating: tsdfPad)
            let tsdfSpan = extents + SIMD3<Float>(repeating: tsdfPad * 2.0)

            bxCount = max(2, Int(ceil(tsdfSpan.x / (voxelSizeMm * 8.0))))
            byCount = max(2, Int(ceil(tsdfSpan.y / (voxelSizeMm * 8.0))))
            bzCount = max(2, Int(ceil(tsdfSpan.z / (voxelSizeMm * 8.0))))
            let (bxy, ov1) = bxCount.multipliedReportingOverflow(by: byCount)
            let (totalVirtualBlocks, ov2) = bxy.multipliedReportingOverflow(by: bzCount)
            if ov1 || ov2 || totalVirtualBlocks > maxVirtualBlocks {
                if voxelSizeMm < 1.0 {
                    voxelSizeMm = min(1.0, voxelSizeMm * 1.25)
                    continue
                }
                throw HyperMeshError.emptyReconstruction("Scene bounds exceed virtual TSDF block limit")
            }

            blockTable = [UInt32](repeating: SparseTSDFVolume.emptyExterior, count: totalVirtualBlocks)
            activeBlockCoords.removeAll(keepingCapacity: true)
            gpuBlockCoords.removeAll(keepingCapacity: true)

            let blockSizeMm = voxelSizeMm * 8.0
            // Classify every virtual block: 0 = exterior, 1 = surface/boundary, 2 = interior (allIn)
            var blockClass = [UInt8](repeating: 0, count: totalVirtualBlocks)
            var anyInCount = 0
            var surfaceCount = 0

            for bz in 0..<bzCount {
                for by in 0..<byCount {
                    for bx in 0..<bxCount {
                        let bOrigin = tsdfOrigin + SIMD3<Float>(Float(bx), Float(by), Float(bz)) * blockSizeMm
                        var anyIn = false
                        var allIn = true
                        let margin = max(hullVoxelSize, blockSizeMm * 0.5)
                        let probes: [SIMD3<Float>] = [
                            bOrigin + SIMD3<Float>(blockSizeMm * 0.5, blockSizeMm * 0.5, blockSizeMm * 0.5),
                            bOrigin + SIMD3<Float>(-margin, -margin, -margin),
                            bOrigin + SIMD3<Float>(blockSizeMm + margin, -margin, -margin),
                            bOrigin + SIMD3<Float>(-margin, blockSizeMm + margin, -margin),
                            bOrigin + SIMD3<Float>(blockSizeMm + margin, blockSizeMm + margin, -margin),
                            bOrigin + SIMD3<Float>(-margin, -margin, blockSizeMm + margin),
                            bOrigin + SIMD3<Float>(blockSizeMm + margin, -margin, blockSizeMm + margin),
                            bOrigin + SIMD3<Float>(-margin, blockSizeMm + margin, blockSizeMm + margin),
                            bOrigin + SIMD3<Float>(blockSizeMm + margin, blockSizeMm + margin, blockSizeMm + margin)
                        ]
                        for p in probes {
                            if sampleHullOcc(p) {
                                anyIn = true
                            } else {
                                allIn = false
                            }
                        }

                        let bFlat = (bz * byCount + by) * bxCount + bx
                        if !anyIn {
                            blockClass[bFlat] = 0
                        } else if allIn && anyMask {
                            blockClass[bFlat] = 2
                            anyInCount += 1
                        } else {
                            blockClass[bFlat] = 1
                            anyInCount += 1
                            surfaceCount += 1
                        }
                    }
                }
            }

            // Activate ALL anyIn blocks (including interior blocks!) whenever total anyIn <= maxActiveBlocks
            // so overhead Z-cone caps and hollow thin-wall interiors can be fully carved by multi-view depth.
            // Fall back to solidInterior (surface + 1-ring promotion) or voxel coarsening ONLY if > maxActiveBlocks.
            if anyInCount <= maxActiveBlocks {
                activeBlockCoords.reserveCapacity(anyInCount)
                gpuBlockCoords.reserveCapacity(anyInCount)
                for bz in 0..<bzCount {
                    for by in 0..<byCount {
                        for bx in 0..<bxCount {
                            let bFlat = (bz * byCount + by) * bxCount + bx
                            if blockClass[bFlat] != 0 {
                                let blockId = UInt32(activeBlockCoords.count)
                                blockTable[bFlat] = blockId
                                activeBlockCoords.append(SIMD3<Int>(bx, by, bz))
                                gpuBlockCoords.append(GPUTSDFBlockCoord(coord: SIMD4<UInt32>(UInt32(bx), UInt32(by), UInt32(bz), 0)))
                            }
                        }
                    }
                }
                break
            } else if surfaceCount <= maxActiveBlocks {
                activeBlockCoords.reserveCapacity(min(anyInCount, maxActiveBlocks))
                gpuBlockCoords.reserveCapacity(min(anyInCount, maxActiveBlocks))
                for bz in 0..<bzCount {
                    for by in 0..<byCount {
                        for bx in 0..<bxCount {
                            let bFlat = (bz * byCount + by) * bxCount + bx
                            if blockClass[bFlat] == 2 {
                                blockTable[bFlat] = SparseTSDFVolume.solidInterior
                            } else if blockClass[bFlat] == 1 {
                                let blockId = UInt32(activeBlockCoords.count)
                                blockTable[bFlat] = blockId
                                activeBlockCoords.append(SIMD3<Int>(bx, by, bz))
                                gpuBlockCoords.append(GPUTSDFBlockCoord(coord: SIMD4<UInt32>(UInt32(bx), UInt32(by), UInt32(bz), 0)))
                            }
                        }
                    }
                }
                // Promote solidInterior blocks within 1 block of surface up to maxActiveBlocks
                let initialSurfaceBlocks = activeBlockCoords
                for b in initialSurfaceBlocks {
                    if activeBlockCoords.count >= maxActiveBlocks { break }
                    for dz in -1...1 {
                        for dy in -1...1 {
                            for dx in -1...1 {
                                if dx == 0 && dy == 0 && dz == 0 { continue }
                                let nb = SIMD3<Int>(b.x + dx, b.y + dy, b.z + dz)
                                if nb.x < 0 || nb.y < 0 || nb.z < 0 || nb.x >= bxCount || nb.y >= byCount || nb.z >= bzCount {
                                    continue
                                }
                                let flat = (nb.z * byCount + nb.y) * bxCount + nb.x
                                if blockTable[flat] == SparseTSDFVolume.solidInterior {
                                    let blockId = UInt32(activeBlockCoords.count)
                                    blockTable[flat] = blockId
                                    activeBlockCoords.append(nb)
                                    gpuBlockCoords.append(GPUTSDFBlockCoord(coord: SIMD4<UInt32>(UInt32(nb.x), UInt32(nb.y), UInt32(nb.z), 0)))
                                    if activeBlockCoords.count >= maxActiveBlocks { break }
                                }
                            }
                        }
                    }
                }
                break
            } else {
                if voxelSizeMm < 1.0 {
                    let nextVoxel = min(1.0, voxelSizeMm * 1.25)
                    emitJSON([
                        "event": "notice",
                        "message": "Active TSDF blocks exceeded RAM cap (\(maxActiveBlocks)); coarsening voxel_size_mm from \(voxelSizeMm) to \(nextVoxel)"
                    ])
                    voxelSizeMm = nextVoxel
                    continue
                }
                throw HyperMeshError.emptyReconstruction(
                    "Active TSDF blocks exceed host RAM budget (\(maxActiveBlocks) blocks) even at 1.0 mm voxel size"
                )
            }
        }
        let nx = bxCount * 8
        let ny = byCount * 8
        let nz = bzCount * 8
        guard nx < (1 << 20) && ny < (1 << 20) && nz < (1 << 20) else {
            throw HyperMeshError.emptyReconstruction("TSDF voxel grid dimensions (\(nx)x\(ny)x\(nz)) exceed 20-bit edge key limit")
        }

        guard !activeBlockCoords.isEmpty else {
            throw HyperMeshError.emptyReconstruction("No active TSDF blocks overlapped the carved Visual Hull")
        }

        let activeVoxelCount = activeBlockCoords.count * 512
        let hasAnyPSNormals = !viewNormalOffset.isEmpty
        guard let tsdfValBuf = device.makeBuffer(
                  length: activeVoxelCount * MemoryLayout<Float>.size,
                  options: .storageModeShared
              ),
              let tsdfSmoothValBuf = device.makeBuffer(
                  length: activeVoxelCount * MemoryLayout<Float>.size,
                  options: .storageModeShared
              ),
              let tsdfWgtBuf = device.makeBuffer(
                  length: activeVoxelCount * MemoryLayout<Float>.size,
                  options: .storageModeShared
              ),
              let tsdfNormBuf = device.makeBuffer(
                  length: hasAnyPSNormals ? (activeVoxelCount * MemoryLayout<SIMD4<Float>>.stride) : 16,
                  options: .storageModeShared
              ),
              let blockCoordsBuf = device.makeBuffer(
                  bytes: gpuBlockCoords,
                  length: gpuBlockCoords.count * MemoryLayout<GPUTSDFBlockCoord>.stride,
                  options: .storageModeShared
              ),
              let blockTableBuf = device.makeBuffer(
                  bytes: blockTable,
                  length: max(4, blockTable.count * MemoryLayout<UInt32>.size),
                  options: .storageModeShared
              ) else {
            throw HyperMeshError.metalBuildFailed("Failed to allocate Sparse TSDF buffers")
        }

        // Seed active voxels from Visual Hull (+1 exterior, -1 interior) with hullPriorWeight = 0.45f
        // (> max single-view free-space carve weight 0.38f so 1 outlier cannot punch a tunnel,
        // while 2+ agreeing views cleanly carve Z-cone caps and hollow interiors).
        let valPtr = tsdfValBuf.contents().bindMemory(to: Float.self, capacity: activeVoxelCount)
        let wgtPtr = tsdfWgtBuf.contents().bindMemory(to: Float.self, capacity: activeVoxelCount)
        memset(tsdfWgtBuf.contents(), 0, activeVoxelCount * MemoryLayout<Float>.size)
        if hasAnyPSNormals {
            memset(tsdfNormBuf.contents(), 0, activeVoxelCount * MemoryLayout<SIMD4<Float>>.stride)
        }

        let hullPriorWeight: Float = 0.45
        for (bIdx, bc) in activeBlockCoords.enumerated() {
            let base = bIdx << 9
            for lz in 0..<8 {
                let gz = bc.z * 8 + lz
                for ly in 0..<8 {
                    let gy = bc.y * 8 + ly
                    for lx in 0..<8 {
                        let gx = bc.x * 8 + lx
                        let pw = tsdfOrigin + SIMD3<Float>(Float(gx) + 0.5, Float(gy) + 0.5, Float(gz) + 0.5) * voxelSizeMm
                        let outsideBounds = pw.x < bMin.x || pw.y < bMin.y || pw.z < bMin.z ||
                                            pw.x > bMax.x || pw.y > bMax.y || pw.z > bMax.z
                        let idx = base | (lz << 6) | (ly << 3) | lx
                        if outsideBounds {
                            // Hard exterior clamp outside bounds_mm (respects turntable bed bounds_mm.min.z)
                            valPtr[idx] = 1.0
                            wgtPtr[idx] = 128.0
                        } else {
                            let insideHull = anyMask ? sampleHullOcc(pw) : false
                            valPtr[idx] = insideHull ? -1.0 : 1.0
                            wgtPtr[idx] = insideHull ? hullPriorWeight : 0.0
                        }
                    }
                }
            }
        }

        // Asymmetric Curless-Levoy truncation (zero bleed across 1.6 mm thin walls, C1 slope across zero)
        let truncPosMm = max(voxelSizeMm * 3.5, 1.25)
        let truncNegMm = min(max(voxelSizeMm * 2.2, 0.70), 1.10)
        var tBatch = 0
        while tBatch < loadedViews.count {
            if isThermalThrottled(ProcessInfo.processInfo.thermalState) && viewsPerBatch > 1 {
                viewsPerBatch = 1
                emitJSON([
                    "event": "notice",
                    "message": "Thermal state elevated during Sparse TSDF; throttling batch size to 1"
                ])
            }
            let tEnd = min(tBatch + viewsPerBatch, loadedViews.count)
            try autoreleasepool {
                let batchViews: [GPUTSDFView] = (tBatch..<tEnd).map { vi in
                    let v = loadedViews[vi]
                    let nOff = viewNormalOffset[vi]
                    return GPUTSDFView(
                        k: v.k, r0: v.r0, r1: v.r1, r2: v.r2,
                        width: UInt32(v.width), height: UInt32(v.height),
                        depthOffset: UInt32(viewPixelOffsets[vi]),
                        confOffset: UInt32(viewPixelOffsets[vi]),
                        maskOffset: UInt32(v.maskOffset),
                        // In Vision-mask mode, Stage 2 trimmed multi-view Visual Hull voting already carved exterior
                        // silhouettes robustly; disable per-view hard wFree=4.0 TSDF mask carving so 1-2 clipped
                        // Vision masks cannot blast holes into the object interior.
                        hasMask: (v.hasMask && !anyVisionMask) ? 1 : 0,
                        normalOffset: UInt32(nOff ?? 0),
                        hasNormals: (nOff != nil) ? 1 : 0,
                        extra: SIMD4<Float>(v.depthSource == "truedepth" ? kTrueDepthConfWeight : 1.0, 0, 0, 0)
                    )
                }
                var params = GPUTSDFParams(
                    originAndVoxel: SIMD4<Float>(tsdfOrigin.x, tsdfOrigin.y, tsdfOrigin.z, voxelSizeMm),
                    truncAndPad: SIMD4<Float>(truncPosMm, truncNegMm, 0, 0),
                    counts: SIMD4<UInt32>(
                        UInt32(activeBlockCoords.count),
                        UInt32(batchViews.count),
                        hasAnyPSNormals ? 1 : 0,
                        0
                    )
                )
                guard let viewBuf = device.makeBuffer(
                          bytes: batchViews,
                          length: batchViews.count * MemoryLayout<GPUTSDFView>.stride,
                          options: .storageModeShared
                      ),
                      let cmdBuf = pipelines.commandQueue.makeCommandBuffer(),
                      let enc = cmdBuf.makeComputeCommandEncoder() else {
                    throw HyperMeshError.metalBuildFailed("Failed to create Sparse TSDF command encoder")
                }
                enc.setComputePipelineState(pipelines.integrateSparseTSDF)
                enc.setBuffer(tsdfValBuf, offset: 0, index: 0)
                enc.setBuffer(tsdfWgtBuf, offset: 0, index: 1)
                enc.setBuffer(tsdfNormBuf, offset: 0, index: 2)
                enc.setBuffer(blockCoordsBuf, offset: 0, index: 3)
                enc.setBuffer(viewBuf, offset: 0, index: 4)
                enc.setBuffer(finalMvsDepthBuf, offset: 0, index: 5)
                enc.setBuffer(finalMvsConfBuf, offset: 0, index: 6)
                enc.setBuffer(masksBuf, offset: 0, index: 7)
                enc.setBuffer(psNormalsBuf, offset: 0, index: 8)
                enc.setBytes(&params, length: MemoryLayout<GPUTSDFParams>.stride, index: 9)

                let tg = MTLSize(width: 256, height: 1, depth: 1)
                let grid = MTLSize(width: activeVoxelCount, height: 1, depth: 1)
                enc.dispatchThreads(grid, threadsPerThreadgroup: tg)
                enc.endEncoding()
                cmdBuf.commit()
                cmdBuf.waitUntilCompleted()
                if let err = cmdBuf.error {
                    throw HyperMeshError.metalBuildFailed("Sparse TSDF GPU error: \(err)")
                }
            }
            tBatch = tEnd
        }

        // 2-pass thin-wall-safe sign-locked TSDF smoothing (0.80 * center + 0.20 * avg6, sign-locked at weight >= 4.0
        // for all non-isolated voxels; collapses 1-voxel topological pinholes/bridges with <= 1 same-sign neighbor).
        try autoreleasepool {
            var sParams = GPUTSDFSmoothParams(
                gridBlocksAndActive: SIMD4<UInt32>(
                    UInt32(bxCount), UInt32(byCount), UInt32(bzCount), UInt32(activeBlockCoords.count)
                ),
                weightsAndPad: SIMD4<Float>(0.20, 4.0, 0, 0)
            )
            guard let cmdBuf = pipelines.commandQueue.makeCommandBuffer() else {
                throw HyperMeshError.metalBuildFailed("Failed to create TSDF smooth command buffer")
            }
            for pass in 0..<2 {
                guard let enc = cmdBuf.makeComputeCommandEncoder() else {
                    throw HyperMeshError.metalBuildFailed("Failed to create TSDF smooth command encoder")
                }
                let srcBuf = (pass == 0) ? tsdfValBuf : tsdfSmoothValBuf
                let dstBuf = (pass == 0) ? tsdfSmoothValBuf : tsdfValBuf
                enc.setComputePipelineState(pipelines.smoothSparseTSDF)
                enc.setBuffer(srcBuf, offset: 0, index: 0)
                enc.setBuffer(dstBuf, offset: 0, index: 1)
                enc.setBuffer(tsdfWgtBuf, offset: 0, index: 2)
                enc.setBuffer(blockCoordsBuf, offset: 0, index: 3)
                enc.setBuffer(blockTableBuf, offset: 0, index: 4)
                enc.setBytes(&sParams, length: MemoryLayout<GPUTSDFSmoothParams>.stride, index: 5)

                enc.dispatchThreads(
                    MTLSize(width: activeVoxelCount, height: 1, depth: 1),
                    threadsPerThreadgroup: MTLSize(width: 256, height: 1, depth: 1)
                )
                enc.endEncoding()
            }
            cmdBuf.commit()
            cmdBuf.waitUntilCompleted()
            if let err = cmdBuf.error {
                throw HyperMeshError.metalBuildFailed("Sparse TSDF smooth GPU error: \(err)")
            }
        }
        let tTsdf1 = DispatchTime.now().uptimeNanoseconds

        emitJSON(["event": "progress", "fraction": 0.85])

        // MARK: Surface Extraction (Watertight Face-Consistent Marching Cubes) + Binary STL Export
        let tMesh0 = DispatchTime.now().uptimeNanoseconds
        // After 2 ping-pong smooth passes (val -> smooth -> val), final smoothed TSDF lives in tsdfValBuf.
        // Run 6-neighbor topological singleton/pinhole despiking + 6-connected exterior air flood-fill
        // to eliminate enclosed micro-cavities and 1-voxel handles/pinholes before Marching Cubes.
        let smoothValPtr = tsdfValBuf.contents().bindMemory(to: Float.self, capacity: activeVoxelCount)
        let scratchValPtr = tsdfSmoothValBuf.contents().bindMemory(to: Float.self, capacity: activeVoxelCount)
        cleanSparseTSDFTopology(
            tsdfValues: UnsafeMutableBufferPointer(start: smoothValPtr, count: activeVoxelCount),
            scratchValues: UnsafeMutableBufferPointer(start: scratchValPtr, count: activeVoxelCount),
            blockTable: blockTable,
            activeBlocks: activeBlockCoords,
            bxCount: bxCount,
            byCount: byCount,
            bzCount: bzCount
        )
        let normCount = hasAnyPSNormals ? activeVoxelCount : 0
        let normPtr = tsdfNormBuf.contents().bindMemory(to: SIMD4<Float>.self, capacity: max(1, normCount))
        let volume = SparseTSDFVolume(
            originMm: tsdfOrigin,
            voxelSizeMm: voxelSizeMm,
            nx: nx,
            ny: ny,
            nz: nz,
            bxCount: bxCount,
            byCount: byCount,
            bzCount: bzCount,
            blockTable: blockTable,
            activeBlocks: activeBlockCoords,
            tsdfValues: UnsafeBufferPointer(start: smoothValPtr, count: activeVoxelCount),
            tsdfWeights: UnsafeBufferPointer(start: wgtPtr, count: activeVoxelCount),
            tsdfNormals: UnsafeBufferPointer(start: normPtr, count: normCount),
            hasPSNormals: hasAnyPSNormals
        )
        let mesh = extractDualContouringMesh(volume: volume, qefLambda: 0.08)
        guard !mesh.triangles.isEmpty else {
            throw HyperMeshError.emptyReconstruction("Dual Contouring extracted 0 triangles")
        }

        let objDir = opts.outputDir.appendingPathComponent("obj", isDirectory: true)
        if isSymlink(objDir) {
            throw HyperMeshError.unsafePath("Refusing symlinked output obj directory: \(objDir.path)")
        }
        try FileManager.default.createDirectory(at: objDir, withIntermediateDirectories: true)
        let stlURL = objDir.appendingPathComponent("hypermesh_mm.stl")
        try writeBinarySTL(mesh: mesh, to: stlURL)

        // Update live preview with the final high-resolution mesh if --live-mesh-out was requested
        if let liveOutURL = opts.liveMeshOutURL {
            try writeOSMBv1(mesh: mesh, to: liveOutURL)
        }
        let tMesh1 = DispatchTime.now().uptimeNanoseconds

        emitJSON(["event": "progress", "fraction": 1.0])
        emitJSON([
            "event": "artifact_ready",
            "path": stlURL.path,
            "completed_requests": 1
        ])

        let totalEndNs = DispatchTime.now().uptimeNanoseconds
        let timings: [String: Double] = [
            "load": msSince(tLoad0, tLoad1),
            "visual_hull": msSince(tHull0, tHull1),
            "patchmatch_mvs": msSince(tMvs0, tMvs1),
            "sparse_tsdf": msSince(tTsdf0, tTsdf1),
            "dual_contouring": msSince(tMesh0, tMesh1),
            "total": msSince(totalStartNs, totalEndNs)
        ]

        emitJSON([
            "event": "completed",
            "engine": "hypermesh",
            "obj_dir": objDir.path,
            "stl_path": stlURL.path,
            "vertex_count": mesh.vertices.count,
            "triangle_count": mesh.triangles.count,
            "active_tsdf_blocks": activeBlockCoords.count,
            "ps_groups": psGroups.count,
            "used_prior_depth": anyPriorDepth,
            "vision_masks_applied": loadSnap.visionApplied,
            "vision_masks_fallback": visionFallback,
            "depth_maps_rotated": loadSnap.depthRotated,
            "silhouette_samples": silhouetteSamples,
            "voxel_size_mm": voxelSizeMm,
            "stage_timings_ms": timings,
            "peak_rss_mb": peakRssMB(),
            "thermal_state": thermalStateName()
        ])
        return 0
    } catch {
        emitJSON([
            "event": "error",
            "engine": "hypermesh",
            "message": "\(error)",
            "peak_rss_mb": peakRssMB(),
            "thermal_state": thermalStateName()
        ])
        return 1
    }
}
