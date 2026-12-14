// SPDX-License-Identifier: AGPL-3.0-or-later
import CoreGraphics
import CoreMotion
import CoreVideo
import Foundation
import ImageIO
import RealityKit

struct EngineOptions {
    var inputDir: URL
    var outputDir: URL
    var detail: PhotogrammetrySession.Request.Detail = .full
    var sensitivity: PhotogrammetrySession.Configuration.FeatureSensitivity = .high
    var ordering: PhotogrammetrySession.Configuration.SampleOrdering = .unordered
    var objectMasking: Bool = false
    var useDepthSidecars: Bool = false
    var checkOnly: Bool = false
}

struct DepthSidecarMeta: Codable {
    var width: Int
    var height: Int
    var gravity: [Double]?
}

func emitJSON(_ dict: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: dict, options: []),
          let str = String(data: data, encoding: .utf8) else {
        return
    }
    print(str)
    fflush(stdout)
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
    var useDepth = false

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
        case "--use-depth-sidecars":
            useDepth = true
        default:
            break
        }
        i += 1
    }

    guard let inP = inputPath, let outP = outputPath else {
        emitJSON([
            "event": "error",
            "message": "Usage: orbitscan-engine --input-dir <dir> --output-dir <dir> [--detail preview|reduced|medium|full|raw] [--sensitivity normal|high] [--ordering unordered|sequential] [--masking true|false] [--use-depth-sidecars]"
        ])
        return nil
    }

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

    return EngineOptions(
        inputDir: URL(fileURLWithPath: inP, isDirectory: true),
        outputDir: URL(fileURLWithPath: outP, isDirectory: true),
        detail: detail,
        sensitivity: sensitivity,
        ordering: ordering,
        objectMasking: masking,
        useDepthSidecars: useDepth
    )
}

func loadImageAsPixelBuffer(url: URL) -> CVPixelBuffer? {
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
          let cgImage = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        return nil
    }
    let width = cgImage.width
    let height = cgImage.height
    var pb: CVPixelBuffer?
    let attrs: [String: Any] = [
        kCVPixelBufferCGImageCompatibilityKey as String: true,
        kCVPixelBufferCGBitmapContextCompatibilityKey as String: true,
        kCVPixelBufferIOSurfacePropertiesKey as String: [:]
    ]
    let status = CVPixelBufferCreate(
        kCFAllocatorDefault,
        width,
        height,
        kCVPixelFormatType_32BGRA,
        attrs as CFDictionary,
        &pb
    )
    guard status == kCVReturnSuccess, let pixelBuffer = pb else { return nil }
    CVPixelBufferLockBaseAddress(pixelBuffer, [])
    defer { CVPixelBufferUnlockBaseAddress(pixelBuffer, []) }

    guard let baseAddr = CVPixelBufferGetBaseAddress(pixelBuffer) else { return nil }
    let bytesPerRow = CVPixelBufferGetBytesPerRow(pixelBuffer)
    let colorSpace = CGColorSpaceCreateDeviceRGB()
    let bitmapInfo = CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.premultipliedFirst.rawValue
    guard let ctx = CGContext(
        data: baseAddr,
        width: width,
        height: height,
        bitsPerComponent: 8,
        bytesPerRow: bytesPerRow,
        space: colorSpace,
        bitmapInfo: bitmapInfo
    ) else { return nil }

    ctx.draw(cgImage, in: CGRect(x: 0, y: 0, width: width, height: height))
    return pixelBuffer
}

func loadDepthFloat32PixelBuffer(binURL: URL, width: Int, height: Int) -> CVPixelBuffer? {
    guard let data = try? Data(contentsOf: binURL),
          data.count == width * height * MemoryLayout<Float32>.size else {
        return nil
    }
    var pb: CVPixelBuffer?
    let attrs: [String: Any] = [
        kCVPixelBufferIOSurfacePropertiesKey as String: [:]
    ]
    let status = CVPixelBufferCreate(
        kCFAllocatorDefault,
        width,
        height,
        kCVPixelFormatType_DepthFloat32,
        attrs as CFDictionary,
        &pb
    )
    guard status == kCVReturnSuccess, let pixelBuffer = pb else { return nil }
    CVPixelBufferLockBaseAddress(pixelBuffer, [])
    defer { CVPixelBufferUnlockBaseAddress(pixelBuffer, []) }

    guard let dstBase = CVPixelBufferGetBaseAddress(pixelBuffer) else { return nil }
    let dstBytesPerRow = CVPixelBufferGetBytesPerRow(pixelBuffer)
    let srcBytesPerRow = width * MemoryLayout<Float32>.size

    data.withUnsafeBytes { rawBuf in
        guard let srcBase = rawBuf.baseAddress else { return }
        for row in 0..<height {
            memcpy(
                dstBase.advanced(by: row * dstBytesPerRow),
                srcBase.advanced(by: row * srcBytesPerRow),
                srcBytesPerRow
            )
        }
    }
    return pixelBuffer
}

struct DepthAugmentedSampleSequence: Sequence {
    let urls: [URL]
    let inputDir: URL

    struct Iterator: IteratorProtocol {
        let urls: [URL]
        let inputDir: URL
        var index: Int = 0

        mutating func next() -> PhotogrammetrySample? {
            while index < urls.count {
                let currentIdx = index
                let url = urls[currentIdx]
                index += 1
                guard let imgBuffer = loadImageAsPixelBuffer(url: url) else { continue }
                var sample = PhotogrammetrySample(id: currentIdx, image: imgBuffer)

                let stem = url.deletingPathExtension().lastPathComponent
                let binURL = inputDir.appendingPathComponent("\(stem)_depth.bin")
                let metaURL = inputDir.appendingPathComponent("\(stem)_depth.json")
                if let metaData = try? Data(contentsOf: metaURL),
                   let meta = try? JSONDecoder().decode(DepthSidecarMeta.self, from: metaData) {
                    if let depthPB = loadDepthFloat32PixelBuffer(binURL: binURL, width: meta.width, height: meta.height) {
                        sample.depthDataMap = depthPB
                    }
                    if let g = meta.gravity, g.count == 3 {
                        sample.gravity = CMAcceleration(x: g[0], y: g[1], z: g[2])
                    }
                }
                return sample
            }
            return nil
        }
    }

    func makeIterator() -> Iterator {
        Iterator(urls: urls, inputDir: inputDir)
    }
}

func buildDepthAugmentedSequence(from inputDir: URL) -> (DepthAugmentedSampleSequence, Int, Int) {
    let fm = FileManager.default
    let exts: Set<String> = ["jpg", "jpeg", "png", "heic", "heif", "tif", "tiff"]
    let urls = ((try? fm.contentsOfDirectory(at: inputDir, includingPropertiesForKeys: nil)) ?? [])
        .filter { exts.contains($0.pathExtension.lowercased()) }
        .sorted { $0.lastPathComponent < $1.lastPathComponent }

    var depthCount = 0
    for u in urls {
        let stem = u.deletingPathExtension().lastPathComponent
        let binURL = inputDir.appendingPathComponent("\(stem)_depth.bin")
        let metaURL = inputDir.appendingPathComponent("\(stem)_depth.json")
        if fm.fileExists(atPath: binURL.path) && fm.fileExists(atPath: metaURL.path) {
            depthCount += 1
        }
    }

    return (DepthAugmentedSampleSequence(urls: urls, inputDir: inputDir), urls.count, depthCount)
}

@main
struct OrbitScanEngineMain {
    static func main() async {
        guard let opts = parseArgs() else {
            exit(2)
        }

        if opts.checkOnly {
            emitJSON([
                "event": "check",
                "supported": PhotogrammetrySession.isSupported,
                "platform": "macOS Apple Silicon RealityKit"
            ])
            exit(PhotogrammetrySession.isSupported ? 0 : 1)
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
        try? fm.removeItem(at: objDir)
        let usdzURL = opts.outputDir.appendingPathComponent("raw_model.usdz")
        try? fm.removeItem(at: usdzURL)

        var config = PhotogrammetrySession.Configuration()
        config.featureSensitivity = opts.sensitivity
        config.sampleOrdering = opts.ordering
        config.isObjectMaskingEnabled = opts.objectMasking

        let session: PhotogrammetrySession
        do {
            if opts.useDepthSidecars {
                let (seq, total, depthCount) = buildDepthAugmentedSequence(from: opts.inputDir)
                emitJSON([
                    "event": "started",
                    "mode": "depth_augmented_sequence",
                    "image_count": total,
                    "depth_sidecar_count": depthCount,
                    "object_masking": opts.objectMasking
                ])
                session = try PhotogrammetrySession(input: seq, configuration: config)
            } else {
                emitJSON([
                    "event": "started",
                    "mode": "directory",
                    "input_dir": opts.inputDir.path,
                    "object_masking": opts.objectMasking
                ])
                session = try PhotogrammetrySession(input: opts.inputDir, configuration: config)
            }
        } catch {
            emitJSON(["event": "error", "message": "Failed to initialize PhotogrammetrySession: \(error)"])
            exit(1)
        }

        // Request textured OBJ folder at full requested detail (for ArUco ortho metrology + STL/CAD export)
        // AND lightweight USDZ preview so RealityKit never meshes full/high detail twice.
        let usdzDetail: PhotogrammetrySession.Request.Detail = (opts.detail == .preview) ? .preview : .reduced
        let requests: [PhotogrammetrySession.Request] = [
            .modelFile(url: objDir, detail: opts.detail),
            .modelFile(url: usdzURL, detail: usdzDetail)
        ]

        var completedCount = 0
        var invalidSamples = 0
        var skippedSamples = 0
        var maxFraction: Double = 0.0

        let outputTask = Task {
            do {
                outputLoop: for try await output in session.outputs {
                    switch output {
                    case .processingComplete:
                        emitJSON([
                            "event": "completed",
                            "obj_dir": objDir.path,
                            "usdz_path": usdzURL.path,
                            "invalid_samples": invalidSamples,
                            "skipped_samples": skippedSamples
                        ])
                        break outputLoop
                    case .requestError(_, let err):
                        emitJSON(["event": "error", "message": "Request error: \(err)"])
                    case .requestComplete(_, let result):
                        completedCount += 1
                        if case .modelFile(let url) = result {
                            emitJSON([
                                "event": "artifact_ready",
                                "path": url.path,
                                "completed_requests": completedCount
                            ])
                        }
                    case .requestProgress(_, let fraction):
                        let clamped = min(1.0, max(0.0, fraction))
                        let overall = min(1.0, (Double(completedCount) + clamped) / Double(max(1, requests.count)))
                        maxFraction = max(maxFraction, overall)
                        emitJSON([
                            "event": "progress",
                            "fraction": maxFraction
                        ])
                    case .inputComplete:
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
    }
}
