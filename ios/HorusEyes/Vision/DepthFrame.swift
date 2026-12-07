import Foundation

enum DepthMode: String, CaseIterable, Identifiable {
    case midas = "MiDaS"
    case lidar = "LiDAR"
    case stereo = "Stereo β"

    var id: Self { self }

    func distanceLabel(_ cm: Float) -> String {
        guard cm.isFinite, cm > 0 else { return "N/A" }
        let prefix = self == .lidar ? "" : "≈ "
        return prefix + String(format: "%.0f cm", cm)
    }

    func unavailableReason(hasHardware: Bool) -> String? {
        guard !hasHardware else { return nil }
        switch self {
        case .midas: return nil
        case .lidar: return "LiDAR scene depth requires a supported iPhone"
        case .stereo: return "Stereo requires a supported rear physical MultiCam pair"
        }
    }
}

struct DepthGeometry {
    let width: Int
    let height: Int
    let fx: Float
    let cx: Float

    var isValid: Bool { width > 0 && height > 0 && fx.isFinite && fx > 0 && cx.isFinite && cx > 0 && cx < Float(width) }
}

struct StereoDisparityPreview {
    let width: Int
    let height: Int
    let pixels: Data
}

struct StereoCalibrationQuality {
    struct Camera {
        let thumbnail: StereoDisparityPreview
        let corners: Int
        let edgeCorners: Int
        let sharpness: Double
        let centerX: Double
        let centerY: Double
        let spread: Double
        var capturesTexture: Bool { corners >= 4 && sharpness >= 1 }
        var framingHint: String {
            if !capturesTexture { return "Hold still · add light or move closer" }
            if edgeCorners * 3 > corners { return "Check the board edges" }
            return "Texture and sharpness detected"
        }
    }

    let a: Camera
    let b: Camera
    let skewMS: Double
    let focusStable: Bool
    var isCandidate: Bool { a.capturesTexture && b.capturesTexture && skewMS <= 8 && focusStable }
}

enum DepthCalibration: String {
    case pchipEstimate
    case sensorMetric
    case required
    case invalid
    case profileValidated
}

enum DepthReadiness: String {
    case captureReady, depthReady, calibrationRequired, calibrationInvalid, insufficientEvidence, stale
}

struct StereoFrameMetrics {
    var stage = "geometry"
    var width = 0
    var height = 0
    var overlapPixels = 0
    var disparityPixels = 0
    var rangeRejected = 0
    var uncertaintyRejected = 0
    var projectionRejected = 0
    var skewMS = 0.0
    var focalPx: Float = 0
    var baselineMM: Float = 0
    var motionPx: Float = 0
    var rectificationMS = 0.0
    var matchingMS = 0.0
}

struct DepthFrame {
    let source: DepthMode
    let timestamp: Double
    let geometry: DepthGeometry
    let width: Int
    let height: Int
    let centimeters: [Float]
    let confidence: [UInt8]
    let detail: String
    var error: String? = nil
    var captureProcessingMS: Double = 0
    var stereoDisparity: StereoDisparityPreview?
    var stereoUncertaintyCM: [Float] = []
    var stereoDepthPreview: StereoDisparityPreview?
    var stereoCalibration: DepthCalibration? = nil
    var stereoMetrics: StereoFrameMetrics? = nil
    var provisionalROICM: Float? = nil
    var calibrationQuality: StereoCalibrationQuality? = nil

    var calibration: DepthCalibration {
        switch source {
        case .midas: return .pchipEstimate
        case .lidar: return .sensorMetric
        case .stereo: return stereoCalibration ?? .required
        }
    }

    var readiness: DepthReadiness {
        if error == "STEREO_CAPTURE_ONLY" || error == "STEREO_PREVIEW" { return .captureReady }
        if source == .stereo {
            if calibration == .invalid { return .calibrationInvalid }
            if calibration == .required { return .calibrationRequired }
        }
        return error == nil && centimeters.indices.contains(where: isValidSample) ? .depthReady : .insufficientEvidence
    }

    var strongCoverage: Double? {
        guard !confidence.isEmpty, confidence.count == centimeters.count else { return nil }
        return Double(confidence.filter { $0 == 2 }.count) / Double(confidence.count)
    }

    func isValidSample(_ index: Int) -> Bool {
        let value = centimeters[index]
        guard value.isFinite, value > 0 else { return false }
        if source == .midas { return true }
        guard confidence.count == centimeters.count, (1...2).contains(confidence[index]) else { return false }
        if source == .lidar { return true }
        return calibration == .profileValidated && stereoUncertaintyCM.count == centimeters.count
            && stereoUncertaintyCM[index].isFinite && stereoUncertaintyCM[index] > 0
    }

    var validityMask: [Bool] { centimeters.indices.map(isValidSample) }

    var coverage: Double {
        guard !centimeters.isEmpty else { return 0 }
        return Double(centimeters.indices.lazy.filter(isValidSample).count) / Double(centimeters.count)
    }

    static func centimeters(meters: Float, confidence: UInt8) -> Float {
        guard confidence == 1 || confidence == 2, meters.isFinite, meters > 0 else { return .nan }
        let cm = meters * 100
        return cm.isFinite ? cm : .nan
    }
}

struct DepthSourceEpoch {
    private(set) var value = 0

    mutating func invalidate() { value += 1 }

    func accepts(_ token: Int, timestamp: Double, now: Double, after: Double) -> Bool {
        value == token && timestamp.isFinite && timestamp > 0 && timestamp > after
            && (-0.05...0.75).contains(now - timestamp)
    }
}

enum StereoCorrespondence {
    static func synchronized(_ first: Double, _ second: Double) -> Bool {
        first.isFinite && second.isFinite && abs(first - second) <= 0.008
    }

    static func depthCM(focalPixels: Float, baselineMM: Float, disparity: Int) -> Float {
        depthCM(focalPixels: focalPixels, baselineMM: baselineMM, subpixelDisparity: Float(disparity))
    }

    static func depthCM(focalPixels: Float, baselineMM: Float, subpixelDisparity: Float) -> Float {
        guard focalPixels.isFinite, focalPixels > 0, baselineMM.isFinite,
              baselineMM > 0, subpixelDisparity.isFinite, subpixelDisparity > 0 else { return .nan }
        let cm = focalPixels * (baselineMM / 10) / subpixelDisparity
        return cm.isFinite ? cm : .nan
    }

    static func disparity(left: [Int], right: [Int], width: Int, height: Int,
                          x: Int, y: Int, maxShift: Int) -> Int? {
        matchDisparity(left: left, right: right, width: width, height: height,
            x: x, y: y, maxShift: maxShift).map { Int($0.rounded()) }
    }

    static func matchDisparity(left: [Int], right: [Int], width: Int, height: Int,
                               x: Int, y: Int, maxShift: Int) -> Float? {
        let radius = 2
        guard width > 2 * radius, height > 2 * radius, left.count == width * height,
              right.count == left.count, x >= radius, x < width - radius,
              y >= radius, y < height - radius, maxShift > 0 else { return nil }

        func match(_ reference: [Int], _ target: [Int], at center: Int, direction: Int) -> Float? {
            var best = Int.max
            var second = Int.max
            var shift = 0
            var low = 255
            var high = 0
            for row in (y - radius)...(y + radius) {
                for column in (center - radius)...(center + radius) {
                    let value = reference[row * width + column]
                    guard value >= 0 else { return nil }
                    low = min(low, value)
                    high = max(high, value)
                }
            }
            guard high - low >= 18 else { return nil }

            var costs = [Int](repeating: Int.max, count: maxShift + 1)
            for candidate in 0...maxShift {
                let destination = center + direction * candidate
                guard destination >= radius, destination < width - radius else { break }
                var score = 0
                var valid = true
                for row in (y - radius)...(y + radius) {
                    for offset in -radius...radius {
                        let other = target[row * width + destination + offset]
                        valid = valid && other >= 0
                        score += abs(reference[row * width + center + offset] - other)
                    }
                }
                guard valid else { continue }
                costs[candidate] = score
                if score < best {
                    second = best
                    best = score
                    shift = candidate
                } else {
                    second = min(second, score)
                }
            }
            guard shift > 0, best <= 25 * 25, second < Int.max,
                  second - best >= max(35, best / 4) else { return nil }
            guard shift < maxShift, costs[shift - 1] < Int.max, costs[shift + 1] < Int.max else {
                return Float(shift)
            }
            let leftCost = Float(costs[shift - 1]), rightCost = Float(costs[shift + 1])
            let curvature = leftCost + rightCost - 2 * Float(best)
            let offset = curvature > 0 ? (leftCost - rightCost) / (2 * curvature) : 0
            return Float(shift) + offset
        }

        guard let shift = match(left, right, at: x, direction: -1),
              let reverse = match(right, left, at: x - Int(shift.rounded()), direction: 1),
              abs(shift - reverse) <= 0.75 else { return nil }
        return shift
    }
}

extension DepthFrame {
    /// Five equal image-width bands over the same chest/head region used for corridor assessment.
    var fiveSectorP10: [Float?] {
        guard error == nil, width >= 5, height >= 5, centimeters.count == width * height else {
            return Array(repeating: nil, count: 5)
        }
        let rows = (height / 10)..<(height * 65 / 100)
        return (0..<5).map { sector in
            let columns = (sector * width / 5)..<((sector + 1) * width / 5)
            var values: [Float] = []
            for y in rows {
                for x in columns {
                    let index = y * width + x
                    if isValidSample(index) { values.append(centimeters[index]) }
                }
            }
            guard values.count * 4 >= rows.count * columns.count * 3 else { return nil }
            values.sort()
            return values[(values.count - 1) / 10]
        }
    }
}
