// SPDX-License-Identifier: AGPL-3.0-or-later
import CoreGraphics
import CoreImage
import CoreMotion
import CoreVideo
import Darwin
import Foundation
import ImageIO
import Metal
import RealityKit
import Vision

struct EngineOptions {
    var inputDir: URL
    var outputDir: URL
    var detail: PhotogrammetrySession.Request.Detail = .full
    var sensitivity: PhotogrammetrySession.Configuration.FeatureSensitivity = .high
    var ordering: PhotogrammetrySession.Configuration.SampleOrdering = .unordered
    var objectMasking: Bool = false
    var visionMask: Bool = false
    var maskDilateFrac: Double = 0.015
    var useDepthSidecars: Bool = false
    var exportUsdz: Bool = false
    var maxImageDim: Int = 0
    var cadFast: Bool = false
    var customDetail: Bool = false
    var maxPolys: Int = 350_000
    var checkpointDir: URL? = nil
    var exportPosesPath: URL? = nil
    var posesOnly: Bool = false
    var pointCloudOutPath: URL? = nil
    var bboxJsonPath: URL? = nil
    var precomputedMasksDir: URL? = nil
    var engine: String = "realitykit"
    var posesJsonPath: URL? = nil
    var voxelSizeMm: Double? = nil
    var liveMeshOutPath: URL? = nil
    var checkOnly: Bool = false
}

func emitJSON(_ dict: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: dict, options: []),
          let str = String(data: data, encoding: .utf8) else {
        return
    }
    print(str)
    fflush(stdout)
}

func peakRssMB() -> Double {
    var usage = rusage()
    guard getrusage(RUSAGE_SELF, &usage) == 0 else { return 0.0 }
    // On macOS, ru_maxrss is reported in bytes
    let mb = Double(usage.ru_maxrss) / (1024.0 * 1024.0)
    return (mb * 100.0).rounded() / 100.0
}

func parseOptionalBoolArg(args: [String], index: inout Int) -> Bool {
    if index + 1 < args.count {
        let next = args[index + 1].lowercased()
        if next == "true" || next == "1" {
            index += 1
            return true
        }
        if next == "false" || next == "0" {
            index += 1
            return false
        }
    }
    return true
}

func parseArgs() -> EngineOptions? {
    let args = Array(CommandLine.arguments.dropFirst())
    if args.contains("--check") {
        return EngineOptions(
            inputDir: URL(fileURLWithPath: "."),
            outputDir: URL(fileURLWithPath: "."),
            checkOnly: true
        )
    }

    var inputPath: String?
    var outputPath: String?
    var detailStr = "full"
    var sensitivityStr = "high"
    var orderingStr = "unordered"
    var masking = false
    var visionMask = false
    var maskDilateFrac = 0.015
    var useDepth = false
    var exportUsdz = false
    var maxImageDim = 0
    var cadFast = false
    var maxPolys = 350_000
    var checkpointPath: String?
    var exportPosesPath: String?
    var posesOnly = false
    var pointCloudOutPath: String?
    var bboxJsonPath: String?
    var precomputedMasksPath: String?
    var engineStr = "realitykit"
    var posesJsonStr: String?
    var voxelSizeMm: Double? = nil
    var liveMeshOutStr: String?

    var i = 0
    while i < args.count {
        let arg = args[i]
        switch arg {
        case "--input-dir":
            if i + 1 < args.count { inputPath = args[i + 1]; i += 1 }
        case "--output-dir":
            if i + 1 < args.count { outputPath = args[i + 1]; i += 1 }
        case "--detail":
            if i + 1 < args.count { detailStr = args[i + 1].lowercased(); i += 1 }
        case "--sensitivity":
            if i + 1 < args.count { sensitivityStr = args[i + 1].lowercased(); i += 1 }
        case "--ordering":
            if i + 1 < args.count { orderingStr = args[i + 1].lowercased(); i += 1 }
        case "--masking":
            if i + 1 < args.count {
                masking = (args[i + 1].lowercased() == "true" || args[i + 1] == "1")
                i += 1
            }
        case "--vision-mask":
            if i + 1 < args.count {
                visionMask = (args[i + 1].lowercased() == "true" || args[i + 1] == "1")
                i += 1
            }
        case "--mask-dilate":
            if i + 1 < args.count {
                if let val = Double(args[i + 1]), val.isFinite {
                    maskDilateFrac = max(0.0, min(0.10, val))
                }
                i += 1
            }
        case "--use-depth-sidecars":
            useDepth = true
        case "--export-usdz":
            exportUsdz = true
        case "--max-image-dim":
            if i + 1 < args.count {
                if let val = Int(args[i + 1]), val >= 0 {
                    maxImageDim = val
                }
                i += 1
            }
        case "--cad-fast", "--no-textures":
            cadFast = parseOptionalBoolArg(args: args, index: &i)
        case "--max-polys":
            if i + 1 < args.count {
                if let val = Int(args[i + 1]), val > 0 {
                    maxPolys = max(1_000, min(20_000_000, val))
                }
                i += 1
            }
        case "--checkpoint-dir":
            if i + 1 < args.count { checkpointPath = args[i + 1]; i += 1 }
        case "--export-poses":
            if i + 1 < args.count { exportPosesPath = args[i + 1]; i += 1 }
        case "--poses-only":
            posesOnly = parseOptionalBoolArg(args: args, index: &i)
        case "--point-cloud-out":
            if i + 1 < args.count { pointCloudOutPath = args[i + 1]; i += 1 }
        case "--bbox-json":
            if i + 1 < args.count { bboxJsonPath = args[i + 1]; i += 1 }
        case "--precomputed-masks-dir":
            if i + 1 < args.count { precomputedMasksPath = args[i + 1]; i += 1 }
        case "--engine":
            if i + 1 < args.count { engineStr = args[i + 1].lowercased(); i += 1 }
        case "--poses-json":
            if i + 1 < args.count { posesJsonStr = args[i + 1]; i += 1 }
        case "--voxel-size-mm":
            if i + 1 < args.count {
                if let val = Double(args[i + 1]), val.isFinite {
                    voxelSizeMm = max(0.15, min(1.0, val))
                }
                i += 1
            }
        case "--live-mesh-out":
            if i + 1 < args.count { liveMeshOutStr = args[i + 1]; i += 1 }
        default:
            break
        }
        i += 1
    }

    guard let inP = inputPath, let outP = outputPath else {
        emitJSON([
            "event": "error",
            "message": "Usage: orbitscan-engine --input-dir <dir> --output-dir <dir> [--engine realitykit|hypermesh] [--poses-json <rig_poses.json>] [--voxel-size-mm 0.25] [--live-mesh-out <preview.osmb>] [--detail preview|reduced|medium|full|raw|custom] [--sensitivity normal|high] [--ordering unordered|sequential] [--masking true|false] [--vision-mask true|false] [--mask-dilate 0.015] [--use-depth-sidecars] [--export-usdz] [--max-image-dim 4032] [--cad-fast|--no-textures] [--max-polys 350000] [--checkpoint-dir <dir>] [--export-poses <file.json>] [--poses-only] [--point-cloud-out <file.json|.ply>] [--bbox-json <file.json>] [--precomputed-masks-dir <dir>]"
        ])
        return nil
    }

    guard engineStr == "realitykit" || engineStr == "hypermesh" else {
        emitJSON([
            "event": "error",
            "message": "Unsupported --engine '\(engineStr)' (expected 'realitykit' or 'hypermesh')"
        ])
        return nil
    }

    let customDetail = (detailStr == "custom")
    let detail: PhotogrammetrySession.Request.Detail
    switch detailStr {
    case "preview": detail = .preview
    case "reduced": detail = .reduced
    case "medium": detail = .medium
    case "raw": detail = .raw
    default: detail = .full
    }

    let sensitivity: PhotogrammetrySession.Configuration.FeatureSensitivity =
        (sensitivityStr == "normal") ? .normal : .high
    let ordering: PhotogrammetrySession.Configuration.SampleOrdering =
        (orderingStr == "sequential") ? .sequential : .unordered

    let precomputedMasksDir = precomputedMasksPath.map { URL(fileURLWithPath: $0, isDirectory: true) }
    let checkpointDir = checkpointPath.map { URL(fileURLWithPath: $0, isDirectory: true) }
    let exportPosesURL = exportPosesPath.map { URL(fileURLWithPath: $0) }
    let pointCloudOutURL = pointCloudOutPath.map { URL(fileURLWithPath: $0) }
    let bboxJsonURL = bboxJsonPath.map { URL(fileURLWithPath: $0) }
    let posesJsonURL = posesJsonStr.map { URL(fileURLWithPath: $0) }
    let liveMeshOutURL = liveMeshOutStr.map { URL(fileURLWithPath: $0) }

    return EngineOptions(
        inputDir: URL(fileURLWithPath: inP, isDirectory: true),
        outputDir: URL(fileURLWithPath: outP, isDirectory: true),
        detail: detail,
        sensitivity: sensitivity,
        ordering: ordering,
        objectMasking: masking || visionMask || (precomputedMasksDir != nil),
        visionMask: visionMask,
        maskDilateFrac: maskDilateFrac,
        useDepthSidecars: useDepth,
        exportUsdz: exportUsdz,
        maxImageDim: maxImageDim,
        cadFast: cadFast,
        customDetail: customDetail,
        maxPolys: maxPolys,
        checkpointDir: checkpointDir,
        exportPosesPath: exportPosesURL,
        posesOnly: posesOnly,
        pointCloudOutPath: pointCloudOutURL,
        bboxJsonPath: bboxJsonURL,
        precomputedMasksDir: precomputedMasksDir,
        engine: engineStr,
        posesJsonPath: posesJsonURL,
        voxelSizeMm: voxelSizeMm,
        liveMeshOutPath: liveMeshOutURL
    )
}

func listInputImageURLs(in inputDir: URL) -> [URL] {
    let fm = FileManager.default
    let exts: Set<String> = ["jpg", "jpeg", "png", "heic", "heif", "tif", "tiff"]
    return ((try? fm.contentsOfDirectory(at: inputDir, includingPropertiesForKeys: nil)) ?? [])
        .filter { url in
            exts.contains(url.pathExtension.lowercased())
                && !isSymlink(url)
                && isPathContained(url, inside: inputDir)
        }
        .sorted { $0.lastPathComponent < $1.lastPathComponent }
}

func directoryNeedsResize(urls: [URL], maxImageDim: Int) -> Bool {
    guard maxImageDim > 0 else { return false }
    for u in urls {
        guard let src = CGImageSourceCreateWithURL(u as CFURL, nil),
              let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [String: Any] else {
            continue
        }
        let w = (props[kCGImagePropertyPixelWidth as String] as? Int) ?? 0
        let h = (props[kCGImagePropertyPixelHeight as String] as? Int) ?? 0
        if max(w, h) > maxImageDim {
            return true
        }
    }
    return false
}

func buildAugmentedSequence(
    urls: [URL],
    inputDir: URL,
    useDepthSidecars: Bool,
    useVisionMask: Bool,
    precomputedMasksDir: URL?,
    maskDilateFrac: Double,
    maxImageDim: Int,
    metrics: StageMetrics
) -> (AugmentedSampleSequence, Int, Int, Int) {
    let fm = FileManager.default
    var depthCount = 0
    if useDepthSidecars {
        for u in urls {
            let stem = u.deletingPathExtension().lastPathComponent
            let binURL = inputDir.appendingPathComponent("\(stem)_depth.bin")
            let metaURL = inputDir.appendingPathComponent("\(stem)_depth.json")
            if fm.fileExists(atPath: binURL.path) && fm.fileExists(atPath: metaURL.path) {
                depthCount += 1
            }
        }
    }

    let thermal = ProcessInfo.processInfo.thermalState
    let workers = recommendedWorkerCount(thermalState: thermal)
    if isThermalThrottled(thermal) {
        emitJSON([
            "event": "notice",
            "message": "Thermal state is \(thermalStateName(thermal)); throttling decode/mask concurrency to 1 worker to protect host thermals"
        ])
    }
    return (
        AugmentedSampleSequence(
            urls: urls,
            inputDir: inputDir,
            useDepthSidecars: useDepthSidecars,
            useVisionMask: useVisionMask,
            precomputedMasksDir: precomputedMasksDir,
            maskDilateFrac: maskDilateFrac,
            maxImageDim: maxImageDim,
            workerCount: workers,
            metrics: metrics
        ),
        urls.count,
        depthCount,
        workers
    )
}

@available(macOS 14.0, *)
func writePosesJSON(
    poses: PhotogrammetrySession.Poses,
    sampleFilenames: [Int: String],
    to outputURL: URL
) throws -> Int {
    let fm = FileManager.default
    let parentDir = outputURL.deletingLastPathComponent()
    try fm.createDirectory(at: parentDir, withIntermediateDirectories: true)

    let urlsBySample = poses.urlsBySample
    let sortedIds = poses.posesBySample.keys.sorted()
    var records: [[String: Any]] = []
    records.reserveCapacity(sortedIds.count)

    for id in sortedIds {
        guard let pose = poses.posesBySample[id] else { continue }
        let filename = urlsBySample[id]?.lastPathComponent
            ?? sampleFilenames[id]
            ?? "sample_\(id)"
        let t = pose.translation
        let q = pose.rotation
        var record: [String: Any] = [
            "id": id,
            "filename": filename,
            "position": [Double(t.x), Double(t.y), Double(t.z)],
            "rotation_quat_xyzw": [Double(q.imag.x), Double(q.imag.y), Double(q.imag.z), Double(q.real)]
        ]
        if #available(macOS 26.0, *) {
            if let k = pose.intrinsics {
                let c0 = k.columns.0
                let c1 = k.columns.1
                let c2 = k.columns.2
                let vals = [
                    Double(c0.x), Double(c1.x), Double(c2.x),
                    Double(c0.y), Double(c1.y), Double(c2.y),
                    Double(c0.z), Double(c1.z), Double(c2.z)
                ]
                if vals.allSatisfy({ $0.isFinite }) {
                    record["intrinsics"] = [
                        [vals[0], vals[1], vals[2]],
                        [vals[3], vals[4], vals[5]],
                        [vals[6], vals[7], vals[8]]
                    ]
                }
            }
            if let ld = pose.lensDistortionData {
                let cx = Double(ld.center.x)
                let cy = Double(ld.center.y)
                let lut = ld.radialLookupTable.map { Double($0) }
                if cx.isFinite && cy.isFinite && lut.allSatisfy({ $0.isFinite }) {
                    record["lensDistortionData"] = [
                        "center": [cx, cy],
                        "radialLookupTable": lut
                    ]
                }
            }
        }
        records.append(record)
    }

    let payload: [String: Any] = ["poses": records]
    let jsonData = try JSONSerialization.data(withJSONObject: payload, options: [.prettyPrinted, .sortedKeys])
    try jsonData.write(to: outputURL, options: .atomic)
    return records.count
}

@main
struct OrbitScanEngineMain {
    static func main() async {
        let processStartNs = DispatchTime.now().uptimeNanoseconds

        guard let opts = parseArgs() else {
            exit(2)
        }

        if opts.checkOnly {
            var visionSupported = false
            var customDetailSupported = false
            if #available(macOS 14.0, *) {
                visionSupported = true
                customDetailSupported = true
            }
            let metalDevice = MTLCreateSystemDefaultDevice()
            let supported = PhotogrammetrySession.isSupported
            let thermal = ProcessInfo.processInfo.thermalState
            let workers = recommendedWorkerCount(thermalState: thermal)
            emitJSON([
                "event": "check",
                "ok": supported,
                "supported": supported,
                "vision_masking_supported": visionSupported,
                "custom_detail_supported": customDetailSupported,
                "poses_only_supported": customDetailSupported,
                "point_cloud_supported": customDetailSupported,
                "bbox_json_supported": customDetailSupported,
                "metal_supported": metalDevice != nil,
                "hypermesh_metal_supported": metalDevice != nil,
                "metal_device": metalDevice?.name ?? "",
                "recommended_workers": workers,
                "thermal_state": thermalStateName(thermal),
                "abi": 2,
                "platform": "macOS Apple Silicon RealityKit"
            ])
            exit(supported ? 0 : 1)
        }

        // Reject symlinked CLI directories and output targets before touching the filesystem
        var cliPathChecks: [(String, URL)] = [
            ("--input-dir", opts.inputDir),
            ("--output-dir", opts.outputDir)
        ]
        if let ckptDir = opts.checkpointDir {
            cliPathChecks.append(("--checkpoint-dir", ckptDir))
        }
        if let masksDir = opts.precomputedMasksDir {
            cliPathChecks.append(("--precomputed-masks-dir", masksDir))
        }
        if let posesURL = opts.exportPosesPath {
            cliPathChecks.append(("--export-poses", posesURL))
            cliPathChecks.append(("--export-poses parent directory", posesURL.deletingLastPathComponent()))
        }
        if let pcURL = opts.pointCloudOutPath {
            cliPathChecks.append(("--point-cloud-out", pcURL))
            cliPathChecks.append(("--point-cloud-out parent directory", pcURL.deletingLastPathComponent()))
        }
        if let bboxURL = opts.bboxJsonPath {
            cliPathChecks.append(("--bbox-json", bboxURL))
            cliPathChecks.append(("--bbox-json parent directory", bboxURL.deletingLastPathComponent()))
        }
        if let posesJsonURL = opts.posesJsonPath {
            cliPathChecks.append(("--poses-json", posesJsonURL))
            cliPathChecks.append(("--poses-json parent directory", posesJsonURL.deletingLastPathComponent()))
        }
        if let liveOutURL = opts.liveMeshOutPath {
            cliPathChecks.append(("--live-mesh-out", liveOutURL))
            cliPathChecks.append(("--live-mesh-out parent directory", liveOutURL.deletingLastPathComponent()))
        }
        for (flag, url) in cliPathChecks where isSymlink(url) {
            emitJSON([
                "event": "error",
                "message": "Refusing symlinked path for \(flag): \(url.path)"
            ])
            exit(1)
        }

        if opts.engine == "hypermesh" {
            guard let posesJsonURL = opts.posesJsonPath else {
                emitJSON([
                    "event": "error",
                    "engine": "hypermesh",
                    "message": "--engine hypermesh requires --poses-json <rig_poses.json>"
                ])
                exit(2)
            }
            let rc = runHyperMeshPipeline(opts: HyperMeshOptions(
                inputDir: opts.inputDir,
                outputDir: opts.outputDir,
                posesJsonURL: posesJsonURL,
                cliVoxelSizeMm: opts.voxelSizeMm,
                liveMeshOutURL: opts.liveMeshOutPath
            ))
            exit(rc)
        }

        guard PhotogrammetrySession.isSupported else {
            emitJSON([
                "event": "error",
                "message": "RealityKit PhotogrammetrySession is not supported on this hardware."
            ])
            exit(1)
        }

        let fm = FileManager.default
        do {
            try fm.createDirectory(at: opts.outputDir, withIntermediateDirectories: true)
        } catch {
            emitJSON(["event": "error", "message": "Failed to create output directory: \(error)"])
            exit(1)
        }

        let objDir = opts.outputDir.appendingPathComponent("obj", isDirectory: true)
        let usdzURL = opts.outputDir.appendingPathComponent("raw_model.usdz")
        if !opts.posesOnly {
            try? fm.removeItem(at: objDir)
            try? fm.removeItem(at: usdzURL)
        }

        var config = PhotogrammetrySession.Configuration()
        config.featureSensitivity = opts.sensitivity
        config.sampleOrdering = opts.ordering
        config.isObjectMaskingEnabled = opts.objectMasking

        var parsedBox: ParsedOrientedBox? = nil
        if !opts.posesOnly, let bboxURL = opts.bboxJsonPath {
            if #available(macOS 14.0, *) {
                do {
                    parsedBox = try loadOrientedBoundingBoxJSON(from: bboxURL)
                } catch {
                    emitJSON([
                        "event": "error",
                        "message": "Failed to load --bbox-json '\(bboxURL.path)': \(error)"
                    ])
                    exit(1)
                }
            } else {
                emitJSON([
                    "event": "notice",
                    "message": "--bbox-json requires macOS 14.0+; proceeding without oriented bounding box"
                ])
            }
        }

        var effectiveDetail: PhotogrammetrySession.Request.Detail = opts.detail
        var cadFastActive = false
        var customDetailActive = false

        // Guard: `--detail raw` with `--bbox-json` MUST never silently route through `.custom`,
        // because Apple RealityKit hard-clamps `.custom` scene meshes at 250k triangles.
        let forceBoxedRaw = (!opts.posesOnly && opts.detail == .raw && opts.bboxJsonPath != nil)
        if !opts.posesOnly && (opts.cadFast || opts.customDetail) && !forceBoxedRaw {
            if #available(macOS 14.0, *) {
                var spec = PhotogrammetrySession.Configuration.CustomDetailSpecification()
                spec.maximumPolygonCount = UInt(opts.maxPolys)
                // Keep diffuseColor albedo unless --cad-fast/--no-textures is set so Stage-2 ortho ArUco calibration still works,
                // while skipping normal/roughness/AO/displacement maps to save RAM and time at high polygon budgets.
                if opts.cadFast {
                    spec.outputTextureMaps = []
                } else {
                    spec.outputTextureMaps = [.diffuseColor]
                    if opts.maxPolys >= 1_000_000 {
                        spec.maximumTextureDimension = .fourK
                    }
                }
                config.customDetailSpecification = spec
                effectiveDetail = .custom
                cadFastActive = opts.cadFast
                customDetailActive = true
            } else {
                emitJSON([
                    "event": "notice",
                    "message": "Custom polygon budget requires macOS 14.0+; falling back to standard detail preset"
                ])
            }
        } else if forceBoxedRaw && (opts.cadFast || opts.customDetail) {
            emitJSON([
                "event": "notice",
                "message": "Boxed --detail raw mode active; keeping .raw instead of .custom to avoid 250k triangle clamp"
            ])
        }

        if let ckptDir = opts.checkpointDir {
            if #available(macOS 14.0, *) {
                do {
                    try fm.createDirectory(at: ckptDir, withIntermediateDirectories: true)
                    config.checkpointDirectory = ckptDir
                } catch {
                    emitJSON(["event": "error", "message": "Failed to create checkpoint directory: \(error)"])
                    exit(1)
                }
            } else {
                emitJSON([
                    "event": "notice",
                    "message": "--checkpoint-dir requires macOS 14.0+; ignoring"
                ])
            }
        }

        let inputURLs = listInputImageURLs(in: opts.inputDir)
        let metrics = StageMetrics()
        let session: PhotogrammetrySession
        let useSequenceMode = opts.useDepthSidecars
            || opts.visionMask
            || (opts.precomputedMasksDir != nil)
            || directoryNeedsResize(urls: inputURLs, maxImageDim: opts.maxImageDim)
        var sampleFilenames: [Int: String] = [:]
        if useSequenceMode {
            for (idx, u) in inputURLs.enumerated() {
                sampleFilenames[idx] = u.lastPathComponent
            }
        }

        do {
            if useSequenceMode {
                let (seq, total, depthCount, workers) = buildAugmentedSequence(
                    urls: inputURLs,
                    inputDir: opts.inputDir,
                    useDepthSidecars: opts.useDepthSidecars,
                    useVisionMask: opts.visionMask,
                    precomputedMasksDir: opts.precomputedMasksDir,
                    maskDilateFrac: opts.maskDilateFrac,
                    maxImageDim: opts.maxImageDim,
                    metrics: metrics
                )
                let modeName: String
                if opts.precomputedMasksDir != nil && opts.useDepthSidecars {
                    modeName = "precomputed_masked_depth_sequence"
                } else if opts.precomputedMasksDir != nil {
                    modeName = "precomputed_masked_sequence"
                } else if opts.useDepthSidecars && opts.visionMask {
                    modeName = "vision_masked_depth_sequence"
                } else if opts.visionMask {
                    modeName = "vision_masked_sequence"
                } else if opts.useDepthSidecars {
                    modeName = "depth_augmented_sequence"
                } else {
                    modeName = "scaled_sequence"
                }
                emitJSON([
                    "event": "started",
                    "mode": modeName,
                    "image_count": total,
                    "depth_sidecar_count": depthCount,
                    "object_masking": opts.objectMasking,
                    "vision_mask": opts.visionMask,
                    "precomputed_masks": opts.precomputedMasksDir != nil,
                    "mask_dilate": opts.maskDilateFrac,
                    "max_image_dim": opts.maxImageDim,
                    "cad_fast": cadFastActive,
                    "custom_detail": customDetailActive,
                    "poses_only": opts.posesOnly,
                    "bbox_applied": parsedBox != nil,
                    "max_polys": opts.maxPolys,
                    "workers": workers,
                    "max_in_flight": recommendedMaxBuffered(workerCount: workers)
                ])
                session = try PhotogrammetrySession(input: seq, configuration: config)
            } else {
                emitJSON([
                    "event": "started",
                    "mode": "directory",
                    "input_dir": opts.inputDir.path,
                    "image_count": inputURLs.count,
                    "object_masking": opts.objectMasking,
                    "vision_mask": false,
                    "precomputed_masks": false,
                    "max_image_dim": opts.maxImageDim,
                    "cad_fast": cadFastActive,
                    "custom_detail": customDetailActive,
                    "poses_only": opts.posesOnly,
                    "bbox_applied": parsedBox != nil,
                    "max_polys": opts.maxPolys
                ])
                session = try PhotogrammetrySession(input: opts.inputDir, configuration: config)
            }
        } catch {
            emitJSON(["event": "error", "message": "Failed to initialize PhotogrammetrySession: \(error)"])
            exit(1)
        }

        // Build PhotogrammetrySession requests:
        // - Pass-1 `--poses-only`: request `.poses` (and optional `.pointCloud` on macOS 14+) without building a mesh.
        // - Standard / Pass-2: primary OBJ request (with optional OrientedBoundingBox geometry) + optional USDZ/poses/pointCloud.
        var requests: [PhotogrammetrySession.Request] = []
        var posesRequested = false
        var pointCloudRequested = false
        let effectivePosesOutURL: URL? = opts.posesOnly
            ? (opts.exportPosesPath ?? opts.outputDir.appendingPathComponent("rk_poses.json"))
            : opts.exportPosesPath

        if opts.posesOnly {
            if #available(macOS 14.0, *) {
                requests.append(.poses)
                posesRequested = true
                if opts.pointCloudOutPath != nil {
                    requests.append(.pointCloud)
                    pointCloudRequested = true
                }
            } else {
                emitJSON([
                    "event": "error",
                    "message": "--poses-only requires macOS 14.0+"
                ])
                exit(1)
            }
        } else {
            if #available(macOS 14.0, *), let box = parsedBox {
                let requestGeometry = makeRequestGeometry(from: box)
                requests.append(.modelFile(url: objDir, detail: effectiveDetail, geometry: requestGeometry))
                if opts.exportUsdz {
                    let usdzDetail: PhotogrammetrySession.Request.Detail = (opts.detail == .preview) ? .preview : .reduced
                    requests.append(.modelFile(url: usdzURL, detail: usdzDetail, geometry: requestGeometry))
                }
            } else {
                requests.append(.modelFile(url: objDir, detail: effectiveDetail))
                if opts.exportUsdz {
                    let usdzDetail: PhotogrammetrySession.Request.Detail = (opts.detail == .preview) ? .preview : .reduced
                    requests.append(.modelFile(url: usdzURL, detail: usdzDetail))
                }
            }
            if effectivePosesOutURL != nil {
                if #available(macOS 14.0, *) {
                    requests.append(.poses)
                    posesRequested = true
                } else {
                    emitJSON([
                        "event": "notice",
                        "message": "--export-poses requires macOS 14.0+; skipping pose export"
                    ])
                }
            }
            if opts.pointCloudOutPath != nil {
                if #available(macOS 14.0, *) {
                    requests.append(.pointCloud)
                    pointCloudRequested = true
                } else {
                    emitJSON([
                        "event": "notice",
                        "message": "--point-cloud-out requires macOS 14.0+; skipping point cloud export"
                    ])
                }
            }
        }

        let sessionProcessStartNs = DispatchTime.now().uptimeNanoseconds
        var inputCompleteNs: UInt64? = nil

        var modelCompletedCount = 0
        var totalCompletedCount = 0
        var posesCompleted = false
        var pointCloudCompleted = false
        var invalidSamples = 0
        var skippedSamples = 0
        var maxFraction: Double = 0.0
        var requestErrors: [String] = []
        var streamFailed = false
        var exportedPosesCount: Int? = nil
        var exportedPointCount: Int? = nil

        func buildStageTimingsMs(endNs: UInt64) -> [String: Double] {
            let snap = metrics.snapshot()
            let totalMs = Double(endNs &- processStartNs) / 1_000_000.0
            let sessionAnchor = inputCompleteNs ?? sessionProcessStartNs
            let sessionMs = Double(endNs &- sessionAnchor) / 1_000_000.0
            let preprocessWallMs = inputCompleteNs.map { Double($0 &- sessionProcessStartNs) / 1_000_000.0 } ?? 0.0
            func round2(_ v: Double) -> Double { (v * 100.0).rounded() / 100.0 }
            return [
                "decode": round2(snap.decodeMs),
                "mask": round2(snap.maskMs),
                "depth": round2(snap.depthMs),
                "preprocess_wall": round2(preprocessWallMs),
                "session": round2(sessionMs),
                "total": round2(totalMs)
            ]
        }

        let outputTask = Task {
            do {
                outputLoop: for try await output in session.outputs {
                    switch output {
                    case .processingComplete:
                        let endNs = DispatchTime.now().uptimeNanoseconds
                        let timings = buildStageTimingsMs(endNs: endNs)
                        let rssMB = peakRssMB()
                        let thermalStr = thermalStateName()
                        let passSucceeded = opts.posesOnly
                            ? (posesCompleted && (!pointCloudRequested || pointCloudCompleted) && requestErrors.isEmpty)
                            : (modelCompletedCount > 0 && requestErrors.isEmpty)
                        if passSucceeded {
                            var donePayload: [String: Any] = [
                                "event": "completed",
                                "poses_only": opts.posesOnly,
                                "bbox_applied": parsedBox != nil,
                                "invalid_samples": invalidSamples,
                                "skipped_samples": skippedSamples,
                                "cad_fast": cadFastActive,
                                "stage_timings_ms": timings,
                                "peak_rss_mb": rssMB,
                                "thermal_state": thermalStr
                            ]
                            if !opts.posesOnly {
                                donePayload["obj_dir"] = objDir.path
                            }
                            if !opts.posesOnly && opts.exportUsdz {
                                donePayload["usdz_path"] = usdzURL.path
                            }
                            if let posesURL = effectivePosesOutURL, let count = exportedPosesCount {
                                donePayload["poses_path"] = posesURL.path
                                donePayload["poses_count"] = count
                            }
                            if let pcURL = opts.pointCloudOutPath, let count = exportedPointCount {
                                donePayload["point_cloud_path"] = pcURL.path
                                donePayload["point_count"] = count
                            }
                            emitJSON(donePayload)
                        } else {
                            emitJSON([
                                "event": "failed",
                                "message": requestErrors.isEmpty
                                    ? "Processing ended without completing any output requests."
                                    : requestErrors.joined(separator: "; "),
                                "completed_requests": totalCompletedCount,
                                "invalid_samples": invalidSamples,
                                "skipped_samples": skippedSamples,
                                "stage_timings_ms": timings,
                                "peak_rss_mb": rssMB,
                                "thermal_state": thermalStr
                            ])
                        }
                        break outputLoop
                    case .requestError(_, let err):
                        let msg = "Request error: \(err)"
                        requestErrors.append(msg)
                        emitJSON(["event": "error", "message": msg])
                    case .requestComplete(_, let result):
                        totalCompletedCount += 1
                        switch result {
                        case .modelFile(let url):
                            modelCompletedCount += 1
                            emitJSON([
                                "event": "artifact_ready",
                                "path": url.path,
                                "completed_requests": modelCompletedCount
                            ])
                        case .poses(let poses):
                            if #available(macOS 14.0, *), let posesURL = effectivePosesOutURL {
                                do {
                                    let count = try writePosesJSON(
                                        poses: poses,
                                        sampleFilenames: sampleFilenames,
                                        to: posesURL
                                    )
                                    exportedPosesCount = count
                                    posesCompleted = true
                                    emitJSON([
                                        "event": "poses_exported",
                                        "path": posesURL.path,
                                        "pose_count": count
                                    ])
                                } catch {
                                    let msg = "Failed to write poses JSON: \(error)"
                                    requestErrors.append(msg)
                                    emitJSON(["event": "error", "message": msg])
                                }
                            }
                        case .pointCloud(let cloud):
                            if #available(macOS 14.0, *), let pcURL = opts.pointCloudOutPath {
                                do {
                                    let count = try writePointCloud(cloud, to: pcURL)
                                    exportedPointCount = count
                                    pointCloudCompleted = true
                                    emitJSON([
                                        "event": "point_cloud_exported",
                                        "path": pcURL.path,
                                        "point_count": count
                                    ])
                                } catch {
                                    let msg = "Failed to write point cloud: \(error)"
                                    requestErrors.append(msg)
                                    emitJSON(["event": "error", "message": msg])
                                }
                            }
                        default:
                            break
                        }
                    case .requestProgress(_, let fraction):
                        let clamped = min(1.0, max(0.0, fraction))
                        let completedForProgress: Int
                        let denom: Double
                        if opts.posesOnly {
                            completedForProgress = totalCompletedCount
                            denom = Double(max(1, requests.count))
                        } else {
                            let auxCount = (posesRequested ? 1 : 0) + (pointCloudRequested ? 1 : 0)
                            completedForProgress = modelCompletedCount
                            denom = Double(max(1, requests.count - auxCount))
                        }
                        let overall = min(1.0, (Double(completedForProgress) + clamped) / denom)
                        maxFraction = max(maxFraction, overall)
                        emitJSON([
                            "event": "progress",
                            "fraction": maxFraction
                        ])
                    case .inputComplete:
                        inputCompleteNs = DispatchTime.now().uptimeNanoseconds
                        emitJSON(["event": "input_complete"])
                    case .invalidSample(let id, let reason):
                        invalidSamples += 1
                        emitJSON(["event": "invalid_sample", "id": id, "reason": reason])
                    case .skippedSample(let id):
                        skippedSamples += 1
                        emitJSON(["event": "skipped_sample", "id": id])
                    case .automaticDownsampling:
                        emitJSON(["event": "notice", "message": "Automatic downsampling applied for memory headroom"])
                    case .processingCancelled:
                        emitJSON(["event": "cancelled"])
                        break outputLoop
                    case .requestProgressInfo(_, let info):
                        var payload: [String: Any] = ["event": "progress_info"]
                        if let eta = info.estimatedRemainingTime {
                            payload["eta_seconds"] = eta
                        }
                        if let stage = info.processingStage {
                            payload["stage"] = String(describing: stage)
                        }
                        emitJSON(payload)
                    case .stitchingIncomplete:
                        emitJSON(["event": "notice", "message": "Stitching incomplete: consider capturing more overlapping angles"])
                    @unknown default:
                        break
                    }
                }
            } catch {
                streamFailed = true
                emitJSON(["event": "error", "message": "Output stream failed: \(error)"])
            }
        }

        do {
            try session.process(requests: requests)
        } catch {
            emitJSON(["event": "error", "message": "session.process failed: \(error)"])
            exit(1)
        }

        await outputTask.value
        let exitSucceeded = !streamFailed && requestErrors.isEmpty && (
            opts.posesOnly
                ? (posesCompleted && (!pointCloudRequested || pointCloudCompleted))
                : (modelCompletedCount > 0)
        )
        if !exitSucceeded {
            exit(1)
        }
    }
}
