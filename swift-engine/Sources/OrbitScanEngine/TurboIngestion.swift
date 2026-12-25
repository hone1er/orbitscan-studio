// SPDX-License-Identifier: AGPL-3.0-or-later
import Accelerate
import CoreGraphics
import CoreImage
import CoreImage.CIFilterBuiltins
import CoreMotion
import CoreVideo
import Darwin
import Foundation
import ImageIO
import RealityKit
import Vision

/// Check via POSIX `lstat` (without trailing slash) so both valid and dangling symlinks are detected.
func isSymlink(_ url: URL) -> Bool {
    var path = url.path
    while path.count > 1 && path.hasSuffix("/") {
        path.removeLast()
    }
    var st = stat()
    guard lstat(path, &st) == 0 else { return false }
    return (st.st_mode & S_IFMT) == S_IFLNK
}

/// Verify that a resolved child path stays strictly inside the resolved parent directory.
func isPathContained(_ child: URL, inside parentDir: URL) -> Bool {
    let resolvedParent = parentDir.resolvingSymlinksInPath().standardizedFileURL.path
    let prefix = resolvedParent.hasSuffix("/") ? resolvedParent : resolvedParent + "/"
    let resolvedChild = child.resolvingSymlinksInPath().standardizedFileURL.path
    return resolvedChild.hasPrefix(prefix)
}

func thermalStateName(_ state: ProcessInfo.ThermalState = ProcessInfo.processInfo.thermalState) -> String {
    switch state {
    case .nominal: return "nominal"
    case .fair: return "fair"
    case .serious: return "serious"
    case .critical: return "critical"
    @unknown default: return "nominal"
    }
}

func isThermalThrottled(_ state: ProcessInfo.ThermalState = ProcessInfo.processInfo.thermalState) -> Bool {
    return state == .serious || state == .critical
}

/// Scale concurrent decode/mask workers dynamically by host unified memory and thermal state:
/// - thermalState .serious / .critical -> 1 worker (host thermal protection)
/// - <= 16 GB RAM (e.g. M1 Pro RackMac) -> 3 workers (keeps RSS <= 4.5 GB target / 5.5 GB cap)
/// - >= 24 GB RAM -> 4 workers
func recommendedWorkerCount(
    physicalMemoryBytes: UInt64 = ProcessInfo.processInfo.physicalMemory,
    thermalState: ProcessInfo.ThermalState = ProcessInfo.processInfo.thermalState
) -> Int {
    if isThermalThrottled(thermalState) {
        return 1
    }
    let threshold24GiB: UInt64 = 24 * 1024 * 1024 * 1024
    return physicalMemoryBytes >= threshold24GiB ? 4 : 3
}

func recommendedMaxBuffered(workerCount: Int) -> Int {
    return max(workerCount + 1, 2)
}

struct DepthSidecarMeta: Codable {
    var width: Int
    var height: Int
    var gravity: [Double]?
    /// EXIF orientation of the original photo, set by the server when it stages an already upright copy.
    var orientation: Int?
}

final class StageMetrics: @unchecked Sendable {
    private let lock = NSLock()
    private var decodeNs: UInt64 = 0
    private var maskNs: UInt64 = 0
    private var depthNs: UInt64 = 0
    private var maskedCount: Int = 0
    private var precomputedMasksUsed: Int = 0
    private var visionMasksUsed: Int = 0
    private var depthSeen: Int = 0
    private var depthUsed: Int = 0

    func record(
        decodeNs: UInt64,
        maskNs: UInt64,
        depthNs: UInt64,
        usedPrecomputedMask: Bool,
        usedVisionMask: Bool,
        sawDepth: Bool,
        usedDepth: Bool
    ) {
        lock.lock()
        defer { lock.unlock() }
        self.decodeNs &+= decodeNs
        self.maskNs &+= maskNs
        self.depthNs &+= depthNs
        if usedPrecomputedMask {
            self.maskedCount += 1
            self.precomputedMasksUsed += 1
        } else if usedVisionMask {
            self.maskedCount += 1
            self.visionMasksUsed += 1
        }
        if sawDepth { self.depthSeen += 1 }
        if usedDepth { self.depthUsed += 1 }
    }

    func snapshot() -> (
        decodeMs: Double,
        maskMs: Double,
        depthMs: Double,
        maskedCount: Int,
        precomputedMasksUsed: Int,
        visionMasksUsed: Int,
        depthSeen: Int,
        depthUsed: Int
    ) {
        lock.lock()
        defer { lock.unlock() }
        return (
            decodeMs: Double(decodeNs) / 1_000_000.0,
            maskMs: Double(maskNs) / 1_000_000.0,
            depthMs: Double(depthNs) / 1_000_000.0,
            maskedCount: maskedCount,
            precomputedMasksUsed: precomputedMasksUsed,
            visionMasksUsed: visionMasksUsed,
            depthSeen: depthSeen,
            depthUsed: depthUsed
        )
    }
}

/// Thread-local worker pipeline (one per concurrent TaskGroup worker) avoiding CoreImage lock contention.
final class FrameWorker {
    private let ciContext = CIContext(options: [
        .useSoftwareRenderer: false,
        .cacheIntermediates: false
    ])

    /// Static binary threshold LUT: pixels >= 96 -> 255, else 0.
    private static let binaryThresholdLUT: [Pixel_8] = (0..<256).map { $0 >= 96 ? 255 : 0 }
    /// Crisp upscale re-binarization LUT: pixels >= 128 -> 255, else 0.
    private static let upscaleThresholdLUT: [Pixel_8] = (0..<256).map { $0 >= 128 ? 255 : 0 }

    func clearCaches() {
        ciContext.clearCaches()
    }

    func loadOrientedImageAndMetadata(url: URL, maxImageDim: Int = 0) -> (CVPixelBuffer, CGImage, [String: Any], Int)? {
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

        // Fast hardware-accelerated ImageIO direct scaled decode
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
        return (pixelBuffer, cgImage, metadata, orientation)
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

        // instanceMask is already compact (~512px max); stride down if ever larger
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
        var scores: [(id: Int, score: Double, cx: Double, cy: Double, areaFrac: Double)] = []
        for id in all {
            let cnt = countById[id] ?? 0
            if cnt < 4 { continue }
            let cx = (sumXById[id] ?? 0.5) / Double(cnt)
            let cy = (sumYById[id] ?? 0.5) / Double(cnt)
            let distSq = (cx - 0.5) * (cx - 0.5) + (cy - 0.5) * (cy - 0.5)
            let areaFrac = Double(cnt) / totalPx
            let borderFrac = Double(borderById[id] ?? 0) / Double(cnt)
            let score = exp(-5.0 * distSq) * sqrt(max(areaFrac, 1e-6)) * max(0.15, 1.0 - 0.75 * borderFrac)
            scores.append((id: id, score: score, cx: cx, cy: cy, areaFrac: areaFrac))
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

    /// Vectorized vImage LUT binarization + histogram coverage check (zero scalar pixel loops).
    private func binarizeAndCheckCoverage(
        pixelBuffer: CVPixelBuffer,
        lut: [Pixel_8]
    ) -> Double? {
        CVPixelBufferLockBaseAddress(pixelBuffer, [])
        defer { CVPixelBufferUnlockBaseAddress(pixelBuffer, []) }
        guard let base = CVPixelBufferGetBaseAddress(pixelBuffer) else { return nil }
        let width = CVPixelBufferGetWidth(pixelBuffer)
        let height = CVPixelBufferGetHeight(pixelBuffer)
        let bpr = CVPixelBufferGetBytesPerRow(pixelBuffer)
        guard width > 0, height > 0 else { return nil }

        var buf = vImage_Buffer(
            data: base,
            height: vImagePixelCount(height),
            width: vImagePixelCount(width),
            rowBytes: bpr
        )
        let lutErr = lut.withUnsafeBufferPointer { ptr in
            vImageTableLookUp_Planar8(&buf, &buf, ptr.baseAddress!, vImage_Flags(kvImageNoFlags))
        }
        guard lutErr == kvImageNoError else { return nil }

        var hist = [vImagePixelCount](repeating: 0, count: 256)
        let histErr = vImageHistogramCalculation_Planar8(&buf, &hist, vImage_Flags(kvImageNoFlags))
        guard histErr == kvImageNoError else { return nil }

        let total = Double(max(1, width * height))
        return Double(hist[255]) / total
    }

    /// Create an IOSurface-backed OneComponent8 CVPixelBuffer.
    private func makeGrayscalePixelBuffer(width: Int, height: Int) -> CVPixelBuffer? {
        var pb: CVPixelBuffer?
        let attrs: [String: Any] = [
            kCVPixelBufferIOSurfacePropertiesKey as String: [:]
        ]
        let status = CVPixelBufferCreate(
            kCFAllocatorDefault,
            width,
            height,
            kCVPixelFormatType_OneComponent8,
            attrs as CFDictionary,
            &pb
        )
        return (status == kCVReturnSuccess) ? pb : nil
    }

    /// Fast 512px Vision foreground mask generation + vImage binarization & upscale (zero 12MP scalar loops).
    func generateObjectMask(for cgImage: CGImage, dilateFrac: Double) -> CVPixelBuffer? {
        guard #available(macOS 14.0, *) else {
            return nil
        }

        let targetW = cgImage.width
        let targetH = cgImage.height
        guard targetW > 0, targetH > 0 else { return nil }

        // Downscale input to <= 512px before Vision inference & morphology (up to 60x fewer pixels!)
        let maxSide = max(targetW, targetH)
        let visionScale: CGFloat = maxSide > 512 ? (512.0 / CGFloat(maxSide)) : 1.0
        let workW = max(16, Int((CGFloat(targetW) * visionScale).rounded()))
        let workH = max(16, Int((CGFloat(targetH) * visionScale).rounded()))

        var workCI = CIImage(cgImage: cgImage)
        if visionScale < 1.0 {
            workCI = workCI
                .transformed(by: CGAffineTransform(scaleX: visionScale, y: visionScale))
                .cropped(to: CGRect(x: 0, y: 0, width: workW, height: workH))
        }

        let handler = VNImageRequestHandler(ciImage: workCI, options: [:])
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
        if Int(mx.width.rounded()) != workW || Int(mx.height.rounded()) != workH {
            maskCI = maskCI.transformed(by: CGAffineTransform(
                scaleX: CGFloat(workW) / max(mx.width, 1.0),
                y: CGFloat(workH) / max(mx.height, 1.0)
            ))
        }
        maskCI = maskCI.cropped(to: CGRect(x: 0, y: 0, width: workW, height: workH))

        // Morphological dilation at 512px working resolution
        let dilateRadius = Float(Double(min(workW, workH)) * dilateFrac)
        if dilateRadius >= 0.75 {
            let dilate = CIFilter.morphologyMaximum()
            dilate.inputImage = maskCI
            dilate.radius = min(dilateRadius, 32.0)
            if let dilated = dilate.outputImage {
                maskCI = dilated.cropped(to: CGRect(x: 0, y: 0, width: workW, height: workH))
            }
        }

        guard let smallMask = makeGrayscalePixelBuffer(width: workW, height: workH) else {
            return nil
        }
        ciContext.render(
            maskCI,
            to: smallMask,
            bounds: CGRect(x: 0, y: 0, width: workW, height: workH),
            colorSpace: CGColorSpaceCreateDeviceGray()
        )

        guard let fgFrac = binarizeAndCheckCoverage(pixelBuffer: smallMask, lut: Self.binaryThresholdLUT) else {
            return nil
        }
        if fgFrac < 0.004 || fgFrac > 0.92 {
            return nil
        }

        if workW == targetW && workH == targetH {
            return smallMask
        }

        // Vectorized vImage upscale to full target resolution + crisp binary LUT pass
        guard let fullMask = makeGrayscalePixelBuffer(width: targetW, height: targetH) else {
            return nil
        }
        CVPixelBufferLockBaseAddress(smallMask, .readOnly)
        CVPixelBufferLockBaseAddress(fullMask, [])
        defer {
            CVPixelBufferUnlockBaseAddress(fullMask, [])
            CVPixelBufferUnlockBaseAddress(smallMask, .readOnly)
        }
        guard let srcBase = CVPixelBufferGetBaseAddress(smallMask),
              let dstBase = CVPixelBufferGetBaseAddress(fullMask) else {
            return nil
        }

        var srcBuf = vImage_Buffer(
            data: srcBase,
            height: vImagePixelCount(workH),
            width: vImagePixelCount(workW),
            rowBytes: CVPixelBufferGetBytesPerRow(smallMask)
        )
        var dstBuf = vImage_Buffer(
            data: dstBase,
            height: vImagePixelCount(targetH),
            width: vImagePixelCount(targetW),
            rowBytes: CVPixelBufferGetBytesPerRow(fullMask)
        )
        let scaleErr = vImageScale_Planar8(&srcBuf, &dstBuf, nil, vImage_Flags(kvImageNoFlags))
        guard scaleErr == kvImageNoError else { return nil }

        let lutErr = Self.upscaleThresholdLUT.withUnsafeBufferPointer { ptr in
            vImageTableLookUp_Planar8(&dstBuf, &dstBuf, ptr.baseAddress!, vImage_Flags(kvImageNoFlags))
        }
        guard lutErr == kvImageNoError else { return nil }
        return fullMask
    }

    /// Load a precomputed mask PNG (<stem>_mask.png or <stem>.png), resize if needed, and binarize via vImage.
    func loadPrecomputedMask(
        masksDir: URL,
        stem: String,
        targetWidth: Int,
        targetHeight: Int
    ) -> CVPixelBuffer? {
        let fm = FileManager.default
        let candidates = [
            masksDir.appendingPathComponent("\(stem)_mask.png"),
            masksDir.appendingPathComponent("\(stem).png")
        ]
        guard let maskURL = candidates.first(where: { candidate in
                  !isSymlink(candidate)
                      && fm.fileExists(atPath: candidate.path)
                      && isPathContained(candidate, inside: masksDir)
              }),
              let src = CGImageSourceCreateWithURL(maskURL as CFURL, nil) else {
            return nil
        }

        let decodeOpts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceShouldCacheImmediately: false,
            kCGImageSourceThumbnailMaxPixelSize: max(targetWidth, targetHeight)
        ]
        guard let cgMask = CGImageSourceCreateThumbnailAtIndex(src, 0, decodeOpts as CFDictionary)
                ?? CGImageSourceCreateImageAtIndex(src, 0, nil) else {
            return nil
        }

        guard let outMask = makeGrayscalePixelBuffer(width: targetWidth, height: targetHeight) else {
            return nil
        }

        var maskCI = CIImage(cgImage: cgMask)
        let mx = maskCI.extent
        if Int(mx.width.rounded()) != targetWidth || Int(mx.height.rounded()) != targetHeight {
            maskCI = maskCI.transformed(by: CGAffineTransform(
                scaleX: CGFloat(targetWidth) / max(mx.width, 1.0),
                y: CGFloat(targetHeight) / max(mx.height, 1.0)
            ))
        }
        maskCI = maskCI.cropped(to: CGRect(x: 0, y: 0, width: targetWidth, height: targetHeight))

        ciContext.render(
            maskCI,
            to: outMask,
            bounds: CGRect(x: 0, y: 0, width: targetWidth, height: targetHeight),
            colorSpace: CGColorSpaceCreateDeviceGray()
        )

        guard let fgFrac = binarizeAndCheckCoverage(pixelBuffer: outMask, lut: Self.binaryThresholdLUT) else {
            return nil
        }
        if fgFrac < 0.001 {
            return nil
        }
        return outMask
    }
}

/// The depth map as the sensor wrote it, turned the same way as the upright photo using vectorized Accelerate vImage.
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
    let srcBytesPerRow = width * MemoryLayout<Float32>.size

    let ok: Bool = data.withUnsafeBytes { rawBuf in
        guard let srcPtr = rawBuf.baseAddress else { return false }
        var srcBuf = vImage_Buffer(
            data: UnsafeMutableRawPointer(mutating: srcPtr),
            height: vImagePixelCount(height),
            width: vImagePixelCount(width),
            rowBytes: srcBytesPerRow
        )
        var dstBuf = vImage_Buffer(
            data: dstBase,
            height: vImagePixelCount(outH),
            width: vImagePixelCount(outW),
            rowBytes: dstBytesPerRow
        )

        var err: vImage_Error = kvImageNoError
        switch exif {
        case 2:
            err = vImageHorizontalReflect_PlanarF(&srcBuf, &dstBuf, vImage_Flags(kvImageNoFlags))
        case 3:
            err = vImageRotate90_PlanarF(&srcBuf, &dstBuf, UInt8(kRotate180DegreesClockwise), 0.0, vImage_Flags(kvImageNoFlags))
        case 4:
            err = vImageVerticalReflect_PlanarF(&srcBuf, &dstBuf, vImage_Flags(kvImageNoFlags))
        case 5:
            // Transpose: dst[y, x] = src[x, y] == rotate90CW followed by horizontal reflect
            var tmp = [Float32](repeating: 0, count: outW * outH)
            err = tmp.withUnsafeMutableBytes { tmpRaw in
                var tmpBuf = vImage_Buffer(
                    data: tmpRaw.baseAddress!,
                    height: vImagePixelCount(outH),
                    width: vImagePixelCount(outW),
                    rowBytes: outW * MemoryLayout<Float32>.size
                )
                let rErr = vImageRotate90_PlanarF(&srcBuf, &tmpBuf, UInt8(kRotate90DegreesClockwise), 0.0, vImage_Flags(kvImageNoFlags))
                guard rErr == kvImageNoError else { return rErr }
                return vImageHorizontalReflect_PlanarF(&tmpBuf, &dstBuf, vImage_Flags(kvImageNoFlags))
            }
        case 6:
            // 90 deg CW: dst[y, x] = src[height - 1 - x, y]
            err = vImageRotate90_PlanarF(&srcBuf, &dstBuf, UInt8(kRotate90DegreesClockwise), 0.0, vImage_Flags(kvImageNoFlags))
        case 7:
            // Anti-transpose: dst[y, x] = src[height - 1 - x, width - 1 - y] == rotate90CW followed by vertical reflect
            var tmp = [Float32](repeating: 0, count: outW * outH)
            err = tmp.withUnsafeMutableBytes { tmpRaw in
                var tmpBuf = vImage_Buffer(
                    data: tmpRaw.baseAddress!,
                    height: vImagePixelCount(outH),
                    width: vImagePixelCount(outW),
                    rowBytes: outW * MemoryLayout<Float32>.size
                )
                let rErr = vImageRotate90_PlanarF(&srcBuf, &tmpBuf, UInt8(kRotate90DegreesClockwise), 0.0, vImage_Flags(kvImageNoFlags))
                guard rErr == kvImageNoError else { return rErr }
                return vImageVerticalReflect_PlanarF(&tmpBuf, &dstBuf, vImage_Flags(kvImageNoFlags))
            }
        case 8:
            // 90 deg CCW: dst[y, x] = src[x, width - 1 - y]
            err = vImageRotate90_PlanarF(&srcBuf, &dstBuf, UInt8(kRotate90DegreesCounterClockwise), 0.0, vImage_Flags(kvImageNoFlags))
        default:
            // EXIF 1 (identity): fast row-wise memcpy
            let copyBytes = width * MemoryLayout<Float32>.size
            if dstBytesPerRow == srcBytesPerRow {
                memcpy(dstBase, srcPtr, copyBytes * height)
            } else {
                for y in 0..<height {
                    memcpy(
                        dstBase.advanced(by: y * dstBytesPerRow),
                        srcPtr.advanced(by: y * srcBytesPerRow),
                        copyBytes
                    )
                }
            }
        }
        return err == kvImageNoError
    }
    return ok ? pixelBuffer : nil
}

/// Ordered, memory-bounded channel bridging a 6-worker concurrent Swift TaskGroup producer
/// to RealityKit's synchronous Sequence/Iterator consumer.
private final class BoundedSampleChannel: @unchecked Sendable {
    private let cond = NSCondition()
    private var slots: [Int: PhotogrammetrySample?] = [:]
    private var nextTakeIndex: Int = 0
    private var nextClaimIndex: Int = 0
    private let totalCount: Int
    private let maxBuffered: Int
    private var cancelled: Bool = false
    private var producerDone: Bool = false

    init(totalCount: Int, maxBuffered: Int) {
        self.totalCount = totalCount
        self.maxBuffered = max(maxBuffered, 1)
    }

    /// Atomically claim the next sample index, waiting if too far ahead of the consumer window.
    func claimNextIndex() -> Int? {
        cond.lock()
        defer { cond.unlock() }
        while !cancelled {
            if nextClaimIndex >= totalCount {
                return nil
            }
            if nextClaimIndex < nextTakeIndex + maxBuffered {
                let idx = nextClaimIndex
                nextClaimIndex += 1
                return idx
            }
            cond.wait()
        }
        return nil
    }

    /// Publish the result for a claimed index. Never deadlocks because `claimNextIndex` bounds the window.
    func publish(index: Int, sample: PhotogrammetrySample?) {
        cond.lock()
        defer { cond.unlock() }
        if !cancelled {
            slots[index] = sample
        }
        cond.broadcast()
    }

    func markProducerDone() {
        cond.lock()
        defer { cond.unlock() }
        producerDone = true
        cond.broadcast()
    }

    func cancel() {
        cond.lock()
        defer { cond.unlock() }
        cancelled = true
        slots.removeAll()
        cond.broadcast()
    }

    /// Blocking ordered pop for RealityKit's `Iterator.next()`. Skips nil (failed) frames cleanly.
    func takeNextValidSample() -> PhotogrammetrySample? {
        cond.lock()
        defer { cond.unlock() }
        while nextTakeIndex < totalCount && !cancelled {
            if let entry = slots.removeValue(forKey: nextTakeIndex) {
                nextTakeIndex += 1
                cond.broadcast()
                if let validSample = entry {
                    return validSample
                }
                // Frame failed to decode; continue to next index
                continue
            }
            if producerDone {
                // No more samples will ever arrive
                return nil
            }
            cond.wait()
        }
        return nil
    }
}

struct AugmentedSampleSequence: Sequence {
    let urls: [URL]
    let inputDir: URL
    let useDepthSidecars: Bool
    let useVisionMask: Bool
    let precomputedMasksDir: URL?
    let maskDilateFrac: Double
    let maxImageDim: Int
    let workerCount: Int
    let metrics: StageMetrics

    final class Iterator: IteratorProtocol {
        private let urls: [URL]
        private let inputDir: URL
        private let useDepthSidecars: Bool
        private let useVisionMask: Bool
        private let precomputedMasksDir: URL?
        private let maskDilateFrac: Double
        private let maxImageDim: Int
        private let workerCount: Int
        private let metrics: StageMetrics
        private let channel: BoundedSampleChannel
        private var started = false
        private var emittedSummary = false

        init(
            urls: [URL],
            inputDir: URL,
            useDepthSidecars: Bool,
            useVisionMask: Bool,
            precomputedMasksDir: URL?,
            maskDilateFrac: Double,
            maxImageDim: Int,
            workerCount: Int,
            metrics: StageMetrics
        ) {
            self.urls = urls
            self.inputDir = inputDir
            self.useDepthSidecars = useDepthSidecars
            self.useVisionMask = useVisionMask
            self.precomputedMasksDir = precomputedMasksDir
            self.maskDilateFrac = maskDilateFrac
            self.maxImageDim = maxImageDim
            self.workerCount = Swift.max(1, Swift.min(workerCount, Swift.max(1, urls.count)))
            self.metrics = metrics
            self.channel = BoundedSampleChannel(
                totalCount: urls.count,
                maxBuffered: recommendedMaxBuffered(workerCount: self.workerCount)
            )
        }

        deinit {
            channel.cancel()
        }

        private func startProducerIfNeeded() {
            guard !started else { return }
            started = true

            let urls = self.urls
            let inputDir = self.inputDir
            let useDepthSidecars = self.useDepthSidecars
            let useVisionMask = self.useVisionMask
            let precomputedMasksDir = self.precomputedMasksDir
            let maskDilateFrac = self.maskDilateFrac
            let maxImageDim = self.maxImageDim
            let workers = self.workerCount
            let metrics = self.metrics
            let channel = self.channel

            Task.detached(priority: .userInitiated) {
                await withTaskGroup(of: Void.self) { group in
                    for _ in 0..<workers {
                        group.addTask {
                            let worker = FrameWorker()
                            var processedByWorker = 0
                            while let idx = channel.claimNextIndex() {
                                let sample: PhotogrammetrySample? = autoreleasepool {
                                    let url = urls[idx]
                                    let stem = url.deletingPathExtension().lastPathComponent

                                    let tDecode0 = DispatchTime.now().uptimeNanoseconds
                                    let decoded = worker.loadOrientedImageAndMetadata(url: url, maxImageDim: maxImageDim)
                                    let tDecode1 = DispatchTime.now().uptimeNanoseconds
                                    let decodeNs = tDecode1 &- tDecode0

                                    guard let (imgBuffer, cgImg, metadata, exifOrientation) = decoded else {
                                        metrics.record(
                                            decodeNs: decodeNs,
                                            maskNs: 0,
                                            depthNs: 0,
                                            usedPrecomputedMask: false,
                                            usedVisionMask: false,
                                            sawDepth: false,
                                            usedDepth: false
                                        )
                                        return nil
                                    }

                                    var built = PhotogrammetrySample(id: idx, image: imgBuffer)
                                    if !metadata.isEmpty {
                                        built.metadata = metadata
                                    }

                                    var maskNs: UInt64 = 0
                                    var usedPrecomputed = false
                                    var usedVision = false
                                    let imgW = CVPixelBufferGetWidth(imgBuffer)
                                    let imgH = CVPixelBufferGetHeight(imgBuffer)

                                    if let masksDir = precomputedMasksDir {
                                        let tM0 = DispatchTime.now().uptimeNanoseconds
                                        if let preMask = worker.loadPrecomputedMask(
                                            masksDir: masksDir,
                                            stem: stem,
                                            targetWidth: imgW,
                                            targetHeight: imgH
                                        ) {
                                            built.objectMask = preMask
                                            usedPrecomputed = true
                                        }
                                        maskNs &+= DispatchTime.now().uptimeNanoseconds &- tM0
                                    }

                                    if !usedPrecomputed && useVisionMask {
                                        let tM0 = DispatchTime.now().uptimeNanoseconds
                                        if let maskPB = worker.generateObjectMask(for: cgImg, dilateFrac: maskDilateFrac) {
                                            built.objectMask = maskPB
                                            usedVision = true
                                        }
                                        maskNs &+= DispatchTime.now().uptimeNanoseconds &- tM0
                                    }

                                    var depthNs: UInt64 = 0
                                    var sawDepth = false
                                    var usedDepth = false
                                    if useDepthSidecars {
                                        let tD0 = DispatchTime.now().uptimeNanoseconds
                                        let binURL = inputDir.appendingPathComponent("\(stem)_depth.bin")
                                        let metaURL = inputDir.appendingPathComponent("\(stem)_depth.json")
                                        if !isSymlink(binURL),
                                           !isSymlink(metaURL),
                                           isPathContained(binURL, inside: inputDir),
                                           isPathContained(metaURL, inside: inputDir),
                                           let metaData = try? Data(contentsOf: metaURL),
                                           let meta = try? JSONDecoder().decode(DepthSidecarMeta.self, from: metaData) {
                                            sawDepth = true
                                            if let depthPB = loadDepthFloat32PixelBuffer(
                                                binURL: binURL,
                                                width: meta.width,
                                                height: meta.height,
                                                orientation: meta.orientation ?? exifOrientation,
                                                imageWidth: imgW,
                                                imageHeight: imgH
                                            ) {
                                                built.depthDataMap = depthPB
                                                usedDepth = true
                                            }
                                            if let g = meta.gravity, g.count == 3 {
                                                built.gravity = CMAcceleration(x: g[0], y: g[1], z: g[2])
                                            }
                                        }
                                        depthNs &+= DispatchTime.now().uptimeNanoseconds &- tD0
                                    }

                                    metrics.record(
                                        decodeNs: decodeNs,
                                        maskNs: maskNs,
                                        depthNs: depthNs,
                                        usedPrecomputedMask: usedPrecomputed,
                                        usedVisionMask: usedVision,
                                        sawDepth: sawDepth,
                                        usedDepth: usedDepth
                                    )
                                    return built
                                }
                                processedByWorker += 1
                                if processedByWorker % 16 == 0 {
                                    worker.clearCaches()
                                }
                                channel.publish(index: idx, sample: sample)
                            }
                            worker.clearCaches()
                        }
                    }
                    await group.waitForAll()
                }
                channel.markProducerDone()
            }
        }

        func next() -> PhotogrammetrySample? {
            startProducerIfNeeded()
            if let sample = channel.takeNextValidSample() {
                return sample
            }
            if !emittedSummary {
                emittedSummary = true
                let snap = metrics.snapshot()
                if snap.depthUsed < snap.depthSeen {
                    emitJSON([
                        "event": "notice",
                        "message": "LiDAR depth did not match the photo for \(snap.depthSeen - snap.depthUsed)/\(snap.depthSeen) frames; using those photos without depth"
                    ])
                }
                if precomputedMasksDir != nil || useVisionMask {
                    emitJSON([
                        "event": "notice",
                        "message": "Foreground masking applied to \(snap.maskedCount)/\(urls.count) frames (precomputed: \(snap.precomputedMasksUsed), vision: \(snap.visionMasksUsed))"
                    ])
                }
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
            precomputedMasksDir: precomputedMasksDir,
            maskDilateFrac: maskDilateFrac,
            maxImageDim: maxImageDim,
            workerCount: workerCount,
            metrics: metrics
        )
    }
}
