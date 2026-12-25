// SPDX-License-Identifier: AGPL-3.0-or-later
import CoreGraphics
import CoreImage
import Darwin
import Foundation
import ImageIO
import Metal
import simd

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
    var pad0: UInt32 = 0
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
}

private struct GPUTSDFParams {
    var originAndVoxel: SIMD4<Float>
    var truncAndPad: SIMD4<Float>
    var counts: SIMD4<UInt32>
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
    let mvsMedianFilter: MTLComputePipelineState
    let integrateSparseTSDF: MTLComputePipelineState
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
        let (pPMF, dPMF) = try buildPipeline(name: "mvs_median_filter_depth")
        let (pTSDF, dTSDF) = try buildPipeline(name: "integrate_sparse_tsdf")
        let (pPS, dPS) = try buildPipeline(name: "solve_photometric_stereo")

        self.carveVisualHull = pVH
        self.patchMatchMVS = pPM
        self.mvsMedianFilter = pPMF
        self.integrateSparseTSDF = pTSDF
        self.solvePhotometricStereo = pPS
        self.archiveCacheHit = cacheHit

        if !cacheHit, let archiveURL = cacheInfo {
            let desc = MTLBinaryArchiveDescriptor()
            if let newArchive = try? device.makeBinaryArchive(descriptor: desc) {
                try? newArchive.addComputePipelineFunctions(descriptor: dVH)
                try? newArchive.addComputePipelineFunctions(descriptor: dPM)
                try? newArchive.addComputePipelineFunctions(descriptor: dPMF)
                try? newArchive.addComputePipelineFunctions(descriptor: dTSDF)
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
    let depthOffset: Int
    let depthWidth: Int
    let depthHeight: Int
    let hasDepth: Bool
    let ledDirCam: SIMD3<Float>?
}

// MARK: - Image / Mask / Depth Loaders

private func decodeGrayscaleUInt8(url: URL, targetW: Int, targetH: Int) throws -> [UInt8] {
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
          let cg = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        throw HyperMeshError.invalidManifest("Failed to decode image: \(url.lastPathComponent)")
    }
    var pixels = [UInt8](repeating: 0, count: targetW * targetH)
    let colorSpace = CGColorSpaceCreateDeviceGray()
    let drew = pixels.withUnsafeMutableBytes { raw -> Bool in
        guard let ctx = CGContext(
            data: raw.baseAddress,
            width: targetW,
            height: targetH,
            bitsPerComponent: 8,
            bytesPerRow: targetW,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.none.rawValue
        ) else {
            return false
        }
        ctx.interpolationQuality = .medium
        ctx.draw(cg, in: CGRect(x: 0, y: 0, width: targetW, height: targetH))
        return true
    }
    guard drew else {
        throw HyperMeshError.invalidManifest("Failed to rasterize grayscale buffer for \(url.lastPathComponent)")
    }
    return pixels
}

private let kMaxPosesJsonBytes: Int64 = 32 * 1024 * 1024
private let kMaxHyperMeshViews: Int = 512
private let kMaxViewDim: Int = 16_384
private let kMaxDepthDim: Int = 4_096
private let kMaxPackedMediaBytes: Int = 512 * 1024 * 1024

private func loadFloat32Depth(
    url: URL,
    width: Int,
    height: Int,
    camDistToBoundsCenterMm: Float
) throws -> [Float] {
    guard width >= 1 && width <= kMaxDepthDim && height >= 1 && height <= kMaxDepthDim else {
        throw HyperMeshError.invalidManifest(
            "Depth dimensions out of allowed range 1...\(kMaxDepthDim): \(width)x\(height)"
        )
    }
    let (pixelCount, ovPixels) = width.multipliedReportingOverflow(by: height)
    let (expectedBytes, ovBytes) = pixelCount.multipliedReportingOverflow(by: MemoryLayout<Float>.size)
    guard !ovPixels && !ovBytes && expectedBytes > 0 && expectedBytes <= kMaxPackedMediaBytes else {
        throw HyperMeshError.invalidManifest("Depth buffer byte size overflow for \(width)x\(height)")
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
    return values
}

// MARK: - HyperMesh Metal Pipeline Runner

struct HyperMeshOptions {
    let inputDir: URL
    let outputDir: URL
    let posesJsonURL: URL
    let cliVoxelSizeMm: Double?
    let liveMeshOutURL: URL?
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
        let bMin = SIMD3<Float>(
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

        // Cap MVS working resolution per view so 16 GB RackMac stays well below 4.5 GB RSS
        let physRAM = ProcessInfo.processInfo.physicalMemory
        let maxWorkingSide = (physRAM >= 24 * 1024 * 1024 * 1024) ? 1024 : 768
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
        var packedImages: [UInt8] = []
        var packedMasks: [UInt8] = []
        var packedPriorDepths: [Float] = []
        var anyMask = false
        var anyPriorDepth = false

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

            let maxDim = max(view.width, view.height)
            let scale: Double = maxDim > maxWorkingSide ? (Double(maxWorkingSide) / Double(maxDim)) : 1.0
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
            let (nextImgCount, ovImgSum) = packedImages.count.addingReportingOverflow(viewPx)
            guard !ovImgSum && nextImgCount < Int(UInt32.max) && nextImgCount <= kMaxPackedMediaBytes else {
                throw HyperMeshError.invalidManifest("Packed grayscale image buffer exceeds RAM / UInt32 offset budget")
            }

            let imgOffset = packedImages.count
            try autoreleasepool {
                let gray = try decodeGrayscaleUInt8(url: imgURL, targetW: w, targetH: h)
                packedImages.append(contentsOf: gray)
            }

            var maskOffset = 0
            var hasMask = false
            if let mURL = maskURL {
                let (nextMaskCount, ovMaskSum) = packedMasks.count.addingReportingOverflow(viewPx)
                guard !ovMaskSum && nextMaskCount < Int(UInt32.max) && nextMaskCount <= kMaxPackedMediaBytes else {
                    throw HyperMeshError.invalidManifest("Packed mask buffer exceeds RAM / UInt32 offset budget")
                }
                maskOffset = packedMasks.count
                try autoreleasepool {
                    let maskBuf = try decodeGrayscaleUInt8(url: mURL, targetW: w, targetH: h)
                    packedMasks.append(contentsOf: maskBuf)
                }
                hasMask = true
                anyMask = true
            }

            var depthOffset = 0
            var depthW = 0
            var depthH = 0
            var hasDepth = false
            if let dURL = depthURL {
                guard let dw = view.depth_width, let dh = view.depth_height,
                      dw >= 1 && dw <= kMaxDepthDim && dh >= 1 && dh <= kMaxDepthDim else {
                    throw HyperMeshError.invalidManifest("depth_bin_path requires valid depth_width/depth_height in 1...\(kMaxDepthDim) on view id \(view.id)")
                }
                let (dPx, ovDPx) = dw.multipliedReportingOverflow(by: dh)
                let (nextDepthCount, ovDSum) = packedPriorDepths.count.addingReportingOverflow(dPx)
                let (nextDepthBytes, ovDBytes) = nextDepthCount.multipliedReportingOverflow(by: MemoryLayout<Float>.size)
                guard !ovDPx && !ovDSum && !ovDBytes && nextDepthCount < Int(UInt32.max) && nextDepthBytes <= kMaxPackedMediaBytes else {
                    throw HyperMeshError.invalidManifest("Packed depth buffer exceeds RAM / UInt32 offset budget")
                }
                depthOffset = packedPriorDepths.count
                let camDist = simd_length(camCenter - boundsCenter)
                try autoreleasepool {
                    let dVals = try loadFloat32Depth(url: dURL, width: dw, height: dh, camDistToBoundsCenterMm: camDist)
                    packedPriorDepths.append(contentsOf: dVals)
                }
                depthW = dw
                depthH = dh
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
                depthOffset: depthOffset,
                depthWidth: depthW,
                depthHeight: depthH,
                hasDepth: hasDepth,
                ledDirCam: ledDir
            ))
        }

        if packedMasks.isEmpty { packedMasks.append(0) }
        if packedPriorDepths.isEmpty { packedPriorDepths.append(0.0) }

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
            "views_per_batch": viewsPerBatch
        ])

        // Upload shared read-only view media buffers (zero-copy unified memory on Apple Silicon)
        guard let imagesBuf = device.makeBuffer(
                  bytes: packedImages,
                  length: max(1, packedImages.count),
                  options: .storageModeShared
              ),
              let masksBuf = device.makeBuffer(
                  bytes: packedMasks,
                  length: max(1, packedMasks.count),
                  options: .storageModeShared
              ),
              let priorDepthBuf = device.makeBuffer(
                  bytes: packedPriorDepths,
                  length: max(4, packedPriorDepths.count * MemoryLayout<Float>.size),
                  options: .storageModeShared
              ) else {
            throw HyperMeshError.metalBuildFailed("Failed to allocate shared Metal view buffers")
        }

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
        let hullCount = hullNx * hullNy * hullNz

        guard let hullBuf = device.makeBuffer(length: hullCount, options: .storageModeShared) else {
            throw HyperMeshError.metalBuildFailed("Failed to allocate Visual Hull buffer")
        }
        memset(hullBuf.contents(), 1, hullCount)

        if anyMask {
            let maskedViews = loadedViews.filter { $0.hasMask }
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
                        flags: SIMD4<Float>(0.0, 0, 0, 0)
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

        // Build flat PMView descriptor table
        let pmViews: [GPUPMView] = loadedViews.map { v in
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
                hasDepth: v.hasDepth ? 1 : 0
            )
        }
        guard let pmViewsBuf = device.makeBuffer(
            bytes: pmViews,
            length: pmViews.count * MemoryLayout<GPUPMView>.stride,
            options: .storageModeShared
        ) else {
            throw HyperMeshError.metalBuildFailed("Failed to allocate PMView buffer")
        }

        // Precompute output offsets for per-view MVS depth & confidence buffers
        var viewPixelOffsets: [Int] = []
        viewPixelOffsets.reserveCapacity(loadedViews.count)
        var totalViewPixels = 0
        for v in loadedViews {
            viewPixelOffsets.append(totalViewPixels)
            totalViewPixels += v.width * v.height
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

        let lidarBandMm: Float = max(2.0, voxelSizeMm * 6.0)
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

                for vi in vBatch..<vEnd {
                    let v = loadedViews[vi]
                    let nbrs = pickNeighbors(for: vi)
                    var nVec = SIMD4<UInt32>(0, 0, 0, 0)
                    for k in 0..<nbrs.count { nVec[k] = nbrs[k] }
                    var params = GPUPMParams(
                        hullOriginAndVoxel: SIMD4<Float>(hullOrigin.x, hullOrigin.y, hullOrigin.z, hullVoxelSize),
                        hullDimsAndRef: SIMD4<UInt32>(UInt32(hullNx), UInt32(hullNy), UInt32(hullNz), UInt32(vi)),
                        neighborIndices: nVec,
                        configU: SIMD4<UInt32>(UInt32(nbrs.count), 64, anyMask ? 1 : 0, 0),
                        configF: SIMD4<Float>(lidarBandMm, 0.65, 0, 0)
                    )
                    let byteOff = viewPixelOffsets[vi] * MemoryLayout<Float>.size
                    enc.setBuffer(rawMvsDepthBuf, offset: byteOff, index: 5)
                    enc.setBuffer(rawMvsConfBuf, offset: byteOff, index: 6)
                    enc.setBytes(&params, length: MemoryLayout<GPUPMParams>.stride, index: 7)

                    let tg = MTLSize(width: 16, height: 16, depth: 1)
                    let grid = MTLSize(width: v.width, height: v.height, depth: 1)
                    enc.dispatchThreads(grid, threadsPerThreadgroup: tg)
                }
                enc.endEncoding()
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

        // Optional 4-LED Photometric Stereo normal pass (groups views sharing camera pose with >=3 LED directions)
        var psGroups: [[Int]] = []
        var usedInPs = Set<Int>()
        for i in 0..<loadedViews.count {
            if usedInPs.contains(i) || loadedViews[i].ledDirCam == nil { continue }
            var grp = [i]
            for j in (i + 1)..<loadedViews.count {
                if usedInPs.contains(j) || loadedViews[j].ledDirCam == nil { continue }
                let a = loadedViews[i]
                let b = loadedViews[j]
                if a.width == b.width && a.height == b.height &&
                   simd_length(a.camCenter - b.camCenter) < 0.5 &&
                   simd_dot(a.opticalAxisW, b.opticalAxisW) > 0.9999 {
                    grp.append(j)
                }
            }
            if grp.count >= 3 {
                psGroups.append(Array(grp.prefix(8)))
                for idx in grp { usedInPs.insert(idx) }
            }
        }

        var viewNormalOffset: [Int: Int] = [:]
        var psNormalTotalPixels = 0
        for grp in psGroups {
            let lead = loadedViews[grp[0]]
            for vi in grp { viewNormalOffset[vi] = psNormalTotalPixels }
            psNormalTotalPixels += lead.width * lead.height
        }
        guard let psNormalsBuf = device.makeBuffer(
            length: max(16, psNormalTotalPixels * MemoryLayout<SIMD4<Float>>.stride),
            options: .storageModeShared
        ) else {
            throw HyperMeshError.metalBuildFailed("Failed to allocate Photometric Stereo normals buffer")
        }

        if !psGroups.isEmpty {
            var psBatch = 0
            while psBatch < psGroups.count {
                if isThermalThrottled(ProcessInfo.processInfo.thermalState) && viewsPerBatch > 1 {
                    viewsPerBatch = 1
                    emitJSON([
                        "event": "notice",
                        "message": "Thermal state elevated during Photometric Stereo; throttling batch size to 1"
                    ])
                }
                let psEnd = min(psBatch + viewsPerBatch, psGroups.count)
                try autoreleasepool {
                    guard let cmdBuf = pipelines.commandQueue.makeCommandBuffer(),
                          let enc = cmdBuf.makeComputeCommandEncoder() else {
                        throw HyperMeshError.metalBuildFailed("Failed to create Photometric Stereo command encoder")
                    }
                    enc.setComputePipelineState(pipelines.solvePhotometricStereo)
                    enc.setBuffer(imagesBuf, offset: 0, index: 0)
                    enc.setBuffer(masksBuf, offset: 0, index: 1)

                    for gi in psBatch..<psEnd {
                        let grp = psGroups[gi]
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
            var exceededCap = false
            outerLoop: for bz in 0..<bzCount {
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
                            blockTable[bFlat] = SparseTSDFVolume.emptyExterior
                        } else if allIn && anyMask {
                            blockTable[bFlat] = SparseTSDFVolume.solidInterior
                        } else {
                            if activeBlockCoords.count >= maxActiveBlocks {
                                exceededCap = true
                                break outerLoop
                            }
                            let blockId = UInt32(activeBlockCoords.count)
                            blockTable[bFlat] = blockId
                            activeBlockCoords.append(SIMD3<Int>(bx, by, bz))
                            gpuBlockCoords.append(GPUTSDFBlockCoord(coord: SIMD4<UInt32>(UInt32(bx), UInt32(by), UInt32(bz), 0)))
                        }
                    }
                }
            }

            if exceededCap {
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
            break
        }
        let nx = bxCount * 8
        let ny = byCount * 8
        let nz = bzCount * 8

        // Also promote solidInterior blocks within 1 block of surface (capped strictly by maxActiveBlocks)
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

        guard !activeBlockCoords.isEmpty else {
            throw HyperMeshError.emptyReconstruction("No active TSDF blocks overlapped the carved Visual Hull")
        }

        let activeVoxelCount = activeBlockCoords.count * 512
        guard let tsdfValBuf = device.makeBuffer(
                  length: activeVoxelCount * MemoryLayout<Float>.size,
                  options: .storageModeShared
              ),
              let tsdfWgtBuf = device.makeBuffer(
                  length: activeVoxelCount * MemoryLayout<Float>.size,
                  options: .storageModeShared
              ),
              let tsdfNormBuf = device.makeBuffer(
                  length: activeVoxelCount * MemoryLayout<SIMD4<Float>>.stride,
                  options: .storageModeShared
              ),
              let blockCoordsBuf = device.makeBuffer(
                  bytes: gpuBlockCoords,
                  length: gpuBlockCoords.count * MemoryLayout<GPUTSDFBlockCoord>.stride,
                  options: .storageModeShared
              ) else {
            throw HyperMeshError.metalBuildFailed("Failed to allocate Sparse TSDF buffers")
        }

        // Seed active voxels from Visual Hull (+1 exterior, -1 interior) with tiny prior weight 0.0
        // so unvisited occluded back-voxels stay watertight while any MVS/LiDAR observation overrides cleanly
        let valPtr = tsdfValBuf.contents().bindMemory(to: Float.self, capacity: activeVoxelCount)
        let wgtPtr = tsdfWgtBuf.contents().bindMemory(to: Float.self, capacity: activeVoxelCount)
        memset(tsdfWgtBuf.contents(), 0, activeVoxelCount * MemoryLayout<Float>.size)
        memset(tsdfNormBuf.contents(), 0, activeVoxelCount * MemoryLayout<SIMD4<Float>>.stride)

        for (bIdx, bc) in activeBlockCoords.enumerated() {
            let base = bIdx << 9
            for lz in 0..<8 {
                let gz = bc.z * 8 + lz
                for ly in 0..<8 {
                    let gy = bc.y * 8 + ly
                    for lx in 0..<8 {
                        let gx = bc.x * 8 + lx
                        let pw = tsdfOrigin + SIMD3<Float>(Float(gx) + 0.5, Float(gy) + 0.5, Float(gz) + 0.5) * voxelSizeMm
                        let insideHull = anyMask ? sampleHullOcc(pw) : false
                        let idx = base | (lz << 6) | (ly << 3) | lx
                        valPtr[idx] = insideHull ? -1.0 : 1.0
                        // Gentle interior prior prevents isolated single-view MVS outliers from carving internal cavities,
                        // while multi-view depth/silhouette observations (weight 4..30) dominate cleanly at surfaces and concavities.
                        wgtPtr[idx] = insideHull ? 0.35 : 0.0
                    }
                }
            }
        }

        let truncDistMm = max(voxelSizeMm * 4.0, 1.25)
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
                        hasMask: v.hasMask ? 1 : 0,
                        normalOffset: UInt32(nOff ?? 0),
                        hasNormals: (nOff != nil) ? 1 : 0
                    )
                }
                var params = GPUTSDFParams(
                    originAndVoxel: SIMD4<Float>(tsdfOrigin.x, tsdfOrigin.y, tsdfOrigin.z, voxelSizeMm),
                    truncAndPad: SIMD4<Float>(truncDistMm, 0, 0, 0),
                    counts: SIMD4<UInt32>(UInt32(activeBlockCoords.count), UInt32(batchViews.count), 0, 0)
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
                enc.setBuffer(mvsDepthBuf, offset: 0, index: 5)
                enc.setBuffer(mvsConfBuf, offset: 0, index: 6)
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
        let tTsdf1 = DispatchTime.now().uptimeNanoseconds

        emitJSON(["event": "progress", "fraction": 0.85])

        // MARK: Surface Extraction (Hermite Dual Contouring) + Watertight Binary STL Export
        let tMesh0 = DispatchTime.now().uptimeNanoseconds
        let normPtr = tsdfNormBuf.contents().bindMemory(to: SIMD4<Float>.self, capacity: activeVoxelCount)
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
            tsdfValues: UnsafeBufferPointer(start: valPtr, count: activeVoxelCount),
            tsdfWeights: UnsafeBufferPointer(start: wgtPtr, count: activeVoxelCount),
            tsdfNormals: UnsafeBufferPointer(start: normPtr, count: activeVoxelCount)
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
