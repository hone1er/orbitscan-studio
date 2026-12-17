// SPDX-License-Identifier: AGPL-3.0-or-later
import CoreGraphics
import CoreImage
import CoreImage.CIFilterBuiltins
import CoreMotion
import CoreVideo
import Foundation
import ImageIO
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
    var checkOnly: Bool = false
}

struct DepthSidecarMeta: Codable {
    var width: Int
    var height: Int
    var gravity: [Double]?
    /// EXIF orientation of the original photo, set by the server when it stages an already upright copy.
    var orientation: Int?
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
    var visionMask = false
    var maskDilateFrac = 0.015
    var useDepth = false
    var exportUsdz = false
    var maxImageDim = 0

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
        default:
            break
        }
        i += 1
    }

    guard let inP = inputPath, let outP = outputPath else {
        emitJSON([
            "event": "error",
            "message": "Usage: orbitscan-engine --input-dir <dir> --output-dir <dir> [--detail preview|reduced|medium|full|raw] [--sensitivity normal|high] [--ordering unordered|sequential] [--masking true|false] [--vision-mask true|false] [--mask-dilate 0.015] [--use-depth-sidecars] [--export-usdz] [--max-image-dim 4032]"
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
        objectMasking: masking || visionMask,
        visionMask: visionMask,
        maskDilateFrac: maskDilateFrac,
        useDepthSidecars: useDepth,
        exportUsdz: exportUsdz,
        maxImageDim: maxImageDim
    )
}

final class VisionMaskGenerator {
    private let ciContext = CIContext(options: [.useSoftwareRenderer: false])

    func loadOrientedImageAndMetadata(url: URL, maxImageDim: Int = 0) -> (CVPixelBuffer, CIImage?, [String: Any], Int)? {
        guard let src = CGImageSourceCreateWithURL(url as CFURL, nil) else {
            return nil
        }

        var metadata: [String: Any] = [:]
        var origW = 0
        var origH = 0
        var orientation = 1
        if let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [String: Any] {
            metadata = props
            origW = (props[kCGImagePropertyPixelWidth as String] as? Int) ?? 0
            origH = (props[kCGImagePropertyPixelHeight as String] as? Int) ?? 0
            orientation = (props[kCGImagePropertyOrientation as String] as? Int) ?? 1
            // Pixels are rendered upright, so reset Orientation to 1
            metadata[kCGImagePropertyOrientation as String] = 1
            if var tiff = metadata[kCGImagePropertyTIFFDictionary as String] as? [String: Any] {
                tiff[kCGImagePropertyTIFFOrientation as String] = 1
                metadata[kCGImagePropertyTIFFDictionary as String] = tiff
            }
        }

        // Fast hardware-accelerated decode directly at maxImageDim via ImageIO when resizing
        // (avoids decompressing 48MP HEIC bitmaps into RAM before downscaling).
        let shouldResize = maxImageDim > 0 && (origW == 0 || origH == 0 || max(origW, origH) > maxImageDim)
        let cgImage: CGImage
        if shouldResize {
            let thumbOpts: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceShouldCacheImmediately: false,
                kCGImageSourceThumbnailMaxPixelSize: maxImageDim
            ]
            guard let thumb = CGImageSourceCreateThumbnailAtIndex(src, 0, thumbOpts as CFDictionary) else {
                return nil
            }
            cgImage = thumb
        } else {
            // Decode upright without downscaling
            let thumbOpts: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceShouldCacheImmediately: false,
                kCGImageSourceThumbnailMaxPixelSize: max(origW, origH, 16384)
            ]
            if let upright = CGImageSourceCreateThumbnailAtIndex(src, 0, thumbOpts as CFDictionary) {
                cgImage = upright
            } else if let fullImg = CGImageSourceCreateImageAtIndex(src, 0, nil) {
                cgImage = fullImg
            } else {
                return nil
            }
        }

        let width = cgImage.width
        let height = cgImage.height
        guard width > 0, height > 0 else { return nil }

        // Keep EXIF pixel dimensions synchronized with the decoded buffer so RealityKit intrinsics stay exact
        metadata[kCGImagePropertyPixelWidth as String] = width
        metadata[kCGImagePropertyPixelHeight as String] = height
        if var exif = metadata[kCGImagePropertyExifDictionary as String] as? [String: Any] {
            exif[kCGImagePropertyExifPixelXDimension as String] = width
            exif[kCGImagePropertyExifPixelYDimension as String] = height
            metadata[kCGImagePropertyExifDictionary as String] = exif
        }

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

        let ciImg = CIImage(cgImage: cgImage)
        ciContext.render(
            ciImg,
            to: pixelBuffer,
            bounds: CGRect(x: 0, y: 0, width: width, height: height),
            colorSpace: CGColorSpaceCreateDeviceRGB()
        )
        return (pixelBuffer, ciImg, metadata, orientation)
    }

    @available(macOS 14.0, *)
    private func selectCentralInstances(observation: VNInstanceMaskObservation) -> IndexSet {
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

        var countById: [Int: Int] = [:]
        var sumXById: [Int: Double] = [:]
        var sumYById: [Int: Double] = [:]
        var borderById: [Int: Int] = [:]

        let borderMarginX = max(2, Int(Double(w) * 0.03))
        let borderMarginY = max(2, Int(Double(h) * 0.03))

        for y in 0..<h {
            let rowPtr = base.advanced(by: y * bpr)
            let isBorderY = (y < borderMarginY || y >= h - borderMarginY)
            for x in 0..<w {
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

        let totalPx = Double(w * h)
        var scores: [(id: Int, score: Double, cx: Double, cy: Double, areaFrac: Double)] = []
        for id in all {
            let cnt = countById[id] ?? 0
            if cnt < 16 { continue }
            let cx = (sumXById[id] ?? 0.5) / Double(cnt)
            let cy = (sumYById[id] ?? 0.5) / Double(cnt)
            let distSq = (cx - 0.5) * (cx - 0.5) + (cy - 0.5) * (cy - 0.5)
            let areaFrac = Double(cnt) / totalPx
            let borderFrac = Double(borderById[id] ?? 0) / Double(cnt)
            // Favor instances near frame center and penalize background objects hugging frame edges
            let score = exp(-5.0 * distSq) * sqrt(max(areaFrac, 1e-6)) * max(0.15, 1.0 - 0.75 * borderFrac)
            scores.append((id: id, score: score, cx: cx, cy: cy, areaFrac: areaFrac))
        }

        guard let best = scores.max(by: { $0.score < $1.score }) else {
            return all
        }

        var selected = IndexSet()
        selected.insert(best.id)
        // Include secondary instances only if they are genuinely central and close to the primary subject
        for item in scores where item.id != best.id {
            let dToBest = hypot(item.cx - best.cx, item.cy - best.cy)
            let dToCenter = hypot(item.cx - 0.5, item.cy - 0.5)
            if dToCenter < 0.25 && dToBest < 0.25 && item.score >= best.score * 0.35 {
                selected.insert(item.id)
            }
        }
        return selected
    }

    func generateObjectMask(for ciImg: CIImage, dilateFrac: Double) -> CVPixelBuffer? {
        guard #available(macOS 14.0, *) else {
            return nil
        }

        let width = Int(ciImg.extent.width.rounded())
        let height = Int(ciImg.extent.height.rounded())
        guard width > 0, height > 0 else { return nil }

        let handler = VNImageRequestHandler(ciImage: ciImg, options: [:])
        let request = VNGenerateForegroundInstanceMaskRequest()
        do {
            try handler.perform([request])
        } catch {
            return nil
        }
        guard let obs = request.results?.first, !obs.allInstances.isEmpty else {
            return nil
        }

        let chosen = selectCentralInstances(observation: obs)
        guard !chosen.isEmpty else { return nil }

        guard let floatMaskPB = try? obs.generateScaledMaskForImage(forInstances: chosen, from: handler) else {
            return nil
        }

        var maskCI = CIImage(cvPixelBuffer: floatMaskPB)
        let mx = maskCI.extent
        if mx.width != CGFloat(width) || mx.height != CGFloat(height) {
            maskCI = maskCI.transformed(by: CGAffineTransform(
                scaleX: CGFloat(width) / max(mx.width, 1.0),
                y: CGFloat(height) / max(mx.height, 1.0)
            ))
        }
        maskCI = maskCI.cropped(to: CGRect(x: 0, y: 0, width: width, height: height))

        // Gentle morphological dilation preserves thin flanges/rims without admitting background clutter
        let dilateRadius = Float(Double(min(width, height)) * dilateFrac)
        if dilateRadius >= 1.0 {
            let dilate = CIFilter.morphologyMaximum()
            dilate.inputImage = maskCI
            dilate.radius = min(dilateRadius, 80.0)
            if let dilated = dilate.outputImage {
                maskCI = dilated.cropped(to: CGRect(x: 0, y: 0, width: width, height: height))
            }
        }

        var outPB: CVPixelBuffer?
        let attrs: [String: Any] = [
            kCVPixelBufferIOSurfacePropertiesKey as String: [:]
        ]
        let status = CVPixelBufferCreate(
            kCFAllocatorDefault,
            width,
            height,
            kCVPixelFormatType_OneComponent8,
            attrs as CFDictionary,
            &outPB
        )
        guard status == kCVReturnSuccess, let u8Mask = outPB else {
            return nil
        }

        ciContext.render(
            maskCI,
            to: u8Mask,
            bounds: CGRect(x: 0, y: 0, width: width, height: height),
            colorSpace: CGColorSpaceCreateDeviceGray()
        )

        // Binarize to clean 0 / 255 mask and validate coverage bounds
        CVPixelBufferLockBaseAddress(u8Mask, [])
        defer { CVPixelBufferUnlockBaseAddress(u8Mask, []) }
        guard let base = CVPixelBufferGetBaseAddress(u8Mask)?.assumingMemoryBound(to: UInt8.self) else {
            return nil
        }
        let bpr = CVPixelBufferGetBytesPerRow(u8Mask)
        var fgCount = 0
        for y in 0..<height {
            let row = base.advanced(by: y * bpr)
            for x in 0..<width {
                if row[x] >= 96 {
                    row[x] = 255
                    fgCount += 1
                } else {
                    row[x] = 0
                }
            }
        }
        let fgFrac = Double(fgCount) / Double(max(1, width * height))
        // Reject degenerate masks (< 0.4% or > 92% of frame)
        if fgFrac < 0.004 || fgFrac > 0.92 {
            return nil
        }
        return u8Mask
    }
}

/// The depth map as the sensor wrote it, turned the same way as the upright photo.
/// RealityKit rejects a whole photo when its depth map has a different shape, so a map that cannot match returns nil.
func loadDepthFloat32PixelBuffer(
    binURL: URL, width: Int, height: Int, orientation: Int, imageWidth: Int, imageHeight: Int
) -> CVPixelBuffer? {
    guard width > 0, height > 0, imageWidth > 0, imageHeight > 0,
          let data = try? Data(contentsOf: binURL),
          data.count == width * height * MemoryLayout<Float32>.size else {
        return nil
    }
    func sameShape(_ w: Int, _ h: Int) -> Bool {
        let depthAspect = Double(w) / Double(h)
        let imageAspect = Double(imageWidth) / Double(imageHeight)
        return abs(depthAspect / imageAspect - 1.0) < 0.02
    }
    // Orientations 5...8 swap width and height. A map that already has the photo's shape was turned before it got here.
    let turned = (5...8).contains(orientation)
    let exif = turned && sameShape(width, height) && !sameShape(height, width) ? 1 : orientation
    let swaps = (5...8).contains(exif)
    let outW = swaps ? height : width
    let outH = swaps ? width : height
    guard sameShape(outW, outH) else { return nil }

    var pb: CVPixelBuffer?
    let attrs: [String: Any] = [
        kCVPixelBufferIOSurfacePropertiesKey as String: [:]
    ]
    let status = CVPixelBufferCreate(
        kCFAllocatorDefault,
        outW,
        outH,
        kCVPixelFormatType_DepthFloat32,
        attrs as CFDictionary,
        &pb
    )
    guard status == kCVReturnSuccess, let pixelBuffer = pb else { return nil }
    CVPixelBufferLockBaseAddress(pixelBuffer, [])
    defer { CVPixelBufferUnlockBaseAddress(pixelBuffer, []) }

    guard let dstBase = CVPixelBufferGetBaseAddress(pixelBuffer) else { return nil }
    let dstBytesPerRow = CVPixelBufferGetBytesPerRow(pixelBuffer)

    data.withUnsafeBytes { rawBuf in
        let src = rawBuf.bindMemory(to: Float32.self)
        for y in 0..<outH {
            let dstRow = dstBase.advanced(by: y * dstBytesPerRow).assumingMemoryBound(to: Float32.self)
            for x in 0..<outW {
                let (sx, sy): (Int, Int)
                switch exif {
                case 2: (sx, sy) = (width - 1 - x, y)
                case 3: (sx, sy) = (width - 1 - x, height - 1 - y)
                case 4: (sx, sy) = (x, height - 1 - y)
                case 5: (sx, sy) = (y, x)
                case 6: (sx, sy) = (y, height - 1 - x)
                case 7: (sx, sy) = (width - 1 - y, height - 1 - x)
                case 8: (sx, sy) = (width - 1 - y, x)
                default: (sx, sy) = (x, y)
                }
                dstRow[x] = src[sy * width + sx]
            }
        }
    }
    return pixelBuffer
}

struct AugmentedSampleSequence: Sequence {
    let urls: [URL]
    let inputDir: URL
    let useDepthSidecars: Bool
    let useVisionMask: Bool
    let maskDilateFrac: Double
    let maxImageDim: Int

    struct Iterator: IteratorProtocol {
        let urls: [URL]
        let inputDir: URL
        let useDepthSidecars: Bool
        let useVisionMask: Bool
        let maskDilateFrac: Double
        let maxImageDim: Int
        let maskGen = VisionMaskGenerator()
        var index: Int = 0
        var maskedCount: Int = 0
        var depthSeen: Int = 0
        var depthUsed: Int = 0

        mutating func next() -> PhotogrammetrySample? {
            while index < urls.count {
                let currentIdx = index
                let url = urls[currentIdx]
                index += 1
                guard let (imgBuffer, ciImg, metadata, exifOrientation) = maskGen.loadOrientedImageAndMetadata(url: url, maxImageDim: maxImageDim) else {
                    continue
                }
                var sample = PhotogrammetrySample(id: currentIdx, image: imgBuffer)
                if !metadata.isEmpty {
                    sample.metadata = metadata
                }

                if useVisionMask, let ci = ciImg {
                    if let maskPB = maskGen.generateObjectMask(for: ci, dilateFrac: maskDilateFrac) {
                        sample.objectMask = maskPB
                        maskedCount += 1
                    }
                }

                if useDepthSidecars {
                    let stem = url.deletingPathExtension().lastPathComponent
                    let binURL = inputDir.appendingPathComponent("\(stem)_depth.bin")
                    let metaURL = inputDir.appendingPathComponent("\(stem)_depth.json")
                    if let metaData = try? Data(contentsOf: metaURL),
                       let meta = try? JSONDecoder().decode(DepthSidecarMeta.self, from: metaData) {
                        depthSeen += 1
                        if let depthPB = loadDepthFloat32PixelBuffer(
                            binURL: binURL,
                            width: meta.width,
                            height: meta.height,
                            orientation: meta.orientation ?? exifOrientation,
                            imageWidth: CVPixelBufferGetWidth(imgBuffer),
                            imageHeight: CVPixelBufferGetHeight(imgBuffer)
                        ) {
                            sample.depthDataMap = depthPB
                            depthUsed += 1
                        }
                        if let g = meta.gravity, g.count == 3 {
                            sample.gravity = CMAcceleration(x: g[0], y: g[1], z: g[2])
                        }
                    }
                }
                if index == urls.count && depthUsed < depthSeen {
                    emitJSON([
                        "event": "notice",
                        "message": "LiDAR depth did not match the photo for \(depthSeen - depthUsed)/\(depthSeen) frames; using those photos without depth"
                    ])
                }
                if index == urls.count && useVisionMask {
                    emitJSON([
                        "event": "notice",
                        "message": "Vision foreground masking applied to \(maskedCount)/\(urls.count) frames"
                    ])
                }
                return sample
            }
            return nil
        }
    }

    func makeIterator() -> Iterator {
        Iterator(
            urls: urls,
            inputDir: inputDir,
            useDepthSidecars: useDepthSidecars,
            useVisionMask: useVisionMask,
            maskDilateFrac: maskDilateFrac,
            maxImageDim: maxImageDim
        )
    }
}

func directoryNeedsResize(inputDir: URL, maxImageDim: Int) -> Bool {
    guard maxImageDim > 0 else { return false }
    let fm = FileManager.default
    let exts: Set<String> = ["jpg", "jpeg", "png", "heic", "heif", "tif", "tiff"]
    let urls = ((try? fm.contentsOfDirectory(at: inputDir, includingPropertiesForKeys: nil)) ?? [])
        .filter { exts.contains($0.pathExtension.lowercased()) }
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
    from inputDir: URL,
    useDepthSidecars: Bool,
    useVisionMask: Bool,
    maskDilateFrac: Double,
    maxImageDim: Int
) -> (AugmentedSampleSequence, Int, Int) {
    let fm = FileManager.default
    let exts: Set<String> = ["jpg", "jpeg", "png", "heic", "heif", "tif", "tiff"]
    let urls = ((try? fm.contentsOfDirectory(at: inputDir, includingPropertiesForKeys: nil)) ?? [])
        .filter { exts.contains($0.pathExtension.lowercased()) }
        .sorted { $0.lastPathComponent < $1.lastPathComponent }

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

    return (
        AugmentedSampleSequence(
            urls: urls,
            inputDir: inputDir,
            useDepthSidecars: useDepthSidecars,
            useVisionMask: useVisionMask,
            maskDilateFrac: maskDilateFrac,
            maxImageDim: maxImageDim
        ),
        urls.count,
        depthCount
    )
}

@main
struct OrbitScanEngineMain {
    static func main() async {
        guard let opts = parseArgs() else {
            exit(2)
        }

        if opts.checkOnly {
            var visionSupported = false
            if #available(macOS 14.0, *) {
                visionSupported = true
            }
            emitJSON([
                "event": "check",
                "supported": PhotogrammetrySession.isSupported,
                "vision_masking_supported": visionSupported,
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
            let needsResize = directoryNeedsResize(inputDir: opts.inputDir, maxImageDim: opts.maxImageDim)
            if opts.useDepthSidecars || opts.visionMask || needsResize {
                let (seq, total, depthCount) = buildAugmentedSequence(
                    from: opts.inputDir,
                    useDepthSidecars: opts.useDepthSidecars,
                    useVisionMask: opts.visionMask,
                    maskDilateFrac: opts.maskDilateFrac,
                    maxImageDim: opts.maxImageDim
                )
                let modeName: String
                if opts.useDepthSidecars && opts.visionMask {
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
                    "mask_dilate": opts.maskDilateFrac,
                    "max_image_dim": opts.maxImageDim
                ])
                session = try PhotogrammetrySession(input: seq, configuration: config)
            } else {
                emitJSON([
                    "event": "started",
                    "mode": "directory",
                    "input_dir": opts.inputDir.path,
                    "object_masking": opts.objectMasking,
                    "vision_mask": false,
                    "max_image_dim": opts.maxImageDim
                ])
                session = try PhotogrammetrySession(input: opts.inputDir, configuration: config)
            }
        } catch {
            emitJSON(["event": "error", "message": "Failed to initialize PhotogrammetrySession: \(error)"])
            exit(1)
        }

        // Request textured OBJ folder at the requested detail (for ArUco ortho metrology + STL/CAD export).
        // Only run a second USDZ mesh/texture pass when --export-usdz is explicitly requested so
        // RealityKit never wastes CPU/RAM meshing and baking textures twice by default.
        var requests: [PhotogrammetrySession.Request] = [
            .modelFile(url: objDir, detail: opts.detail)
        ]
        if opts.exportUsdz {
            let usdzDetail: PhotogrammetrySession.Request.Detail = (opts.detail == .preview) ? .preview : .reduced
            requests.append(.modelFile(url: usdzURL, detail: usdzDetail))
        }

        var completedCount = 0
        var invalidSamples = 0
        var skippedSamples = 0
        var maxFraction: Double = 0.0
        var requestErrors: [String] = []
        var streamFailed = false

        let outputTask = Task {
            do {
                outputLoop: for try await output in session.outputs {
                    switch output {
                    case .processingComplete:
                        if completedCount > 0 && requestErrors.isEmpty {
                            var donePayload: [String: Any] = [
                                "event": "completed",
                                "obj_dir": objDir.path,
                                "invalid_samples": invalidSamples,
                                "skipped_samples": skippedSamples
                            ]
                            if opts.exportUsdz {
                                donePayload["usdz_path"] = usdzURL.path
                            }
                            emitJSON(donePayload)
                        } else {
                            emitJSON([
                                "event": "failed",
                                "message": requestErrors.isEmpty
                                    ? "Processing ended without completing any output requests."
                                    : requestErrors.joined(separator: "; "),
                                "completed_requests": completedCount,
                                "invalid_samples": invalidSamples,
                                "skipped_samples": skippedSamples
                            ])
                        }
                        break outputLoop
                    case .requestError(_, let err):
                        let msg = "Request error: \(err)"
                        requestErrors.append(msg)
                        emitJSON(["event": "error", "message": msg])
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
        if streamFailed || !requestErrors.isEmpty || completedCount == 0 {
            exit(1)
        }
    }
}
