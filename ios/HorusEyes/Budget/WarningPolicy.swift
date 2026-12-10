import Foundation

enum DistanceRisk: String {
    case unknown, critical, danger, warning, clear

    static func classify(_ cm: Float) -> Self {
        guard cm.isFinite, cm > 0 else { return .unknown }
        if cm < Config.distCriticalCM { return .critical }
        if cm < Config.distDangerCM { return .danger }
        if cm < Config.distWarningCM { return .warning }
        return .clear
    }
}

struct ObservationQuality {
    static let defaultLuma = 24.0
    static let defaultVariance = 30.0
    static let degradationLimit = 0.85

    let meanLuma: Double
    let laplacianVariance: Double

    // Mốc Y0 và V0 dùng để tính độ suy giảm Q.
    func degradation(lumaReference: Double = ObservationQuality.defaultLuma,
                     varianceReference: Double = ObservationQuality.defaultVariance) -> Double {
        guard meanLuma.isFinite, laplacianVariance.isFinite, lumaReference > 0,
              varianceReference > 0 else { return 1 }
        return max(0, min(1, max(1 - meanLuma / lumaReference, 1 - laplacianVariance / varianceReference)))
    }

    // Stride skips stencil centers while the stencil itself uses adjacent pixels.
    static func measure(width: Int, height: Int, luma: (Int, Int) -> Double) -> Self? {
        guard width > 2, height > 2 else { return nil }
        let step = max(1, max(width, height) / 64)
        var brightness = 0.0, sum = 0.0, squared = 0.0, count = 0.0
        for y in stride(from: 1, to: height - 1, by: step) {
            for x in stride(from: 1, to: width - 1, by: step) {
                let center = luma(x, y)
                let laplace = luma(x - 1, y) + luma(x + 1, y) + luma(x, y - 1) + luma(x, y + 1) - 4 * center
                brightness += center
                sum += laplace
                squared += laplace * laplace
                count += 1
            }
        }
        return Self(meanLuma: brightness / count, laplacianVariance: max(0, squared / count - pow(sum / count, 2)))
    }

    static func permits(source: DepthMode, rgb: Self?, age: Double, yawRate: Float,
                        wellSupported: Bool, settling: Bool, stereoSkewMS: Double?) -> Bool {
        guard (0...0.75).contains(age), wellSupported, !settling else { return false }
        if source == .lidar { return true }
        if source == .stereo, !(0...8).contains(stereoSkewMS ?? .infinity) { return false }
        guard let rgb, rgb.meanLuma.isFinite, rgb.laplacianVariance.isFinite else { return false }
        // Q vẫn được ghi nhận; tương phản thấp đơn lẻ không phủ định độ sâu có hỗ trợ.
        return rgb.meanLuma >= defaultLuma * (1 - degradationLimit)
    }
}

// Chỉ tích lũy suy giảm ảnh khi khung hiện tại vẫn có độ sâu mới, hợp lệ.
struct ObservationQualityGate {
    private var degradedSince: Double?
    private var lastTime: Double?
    mutating func permits(source: DepthMode, rgb: ObservationQuality?, age: Double, yawRate: Float,
                          wellSupported: Bool, settling: Bool, stereoSkewMS: Double?, at time: Double) -> Bool {
        guard time.isFinite, (0...0.75).contains(age), wellSupported, !settling,
              source != .stereo || (0...8).contains(stereoSkewMS ?? .infinity) else {
            degradedSince = nil
            lastTime = nil
            return false
        }
        if lastTime.map({ time <= $0 || time - $0 > (Config.refinedCoverage ? 0.75 : 0.25) }) ?? true { degradedSince = nil }
        lastTime = time
        if ObservationQuality.permits(source: source, rgb: rgb, age: age, yawRate: yawRate,
              wellSupported: wellSupported, settling: settling, stereoSkewMS: stereoSkewMS) {
            degradedSince = nil
            return true
        }
        guard let rgb, rgb.meanLuma.isFinite, rgb.laplacianVariance.isFinite else { return false }
        degradedSince = degradedSince ?? time
        return time - degradedSince! < 0.30
    }
}

struct WarningTermination {
    enum State: String { case clear, warning, caution }
    struct Decision {
        let a: Bool
        let h: Bool
        let n: Bool
        let s: Bool
        let eligible: Bool
        let state: State
        let reason: String
        var retainingWarning = false
    }

    static let clearanceFrames = 3
    static let clearanceSeconds = 0.10
    static let maxFrameGap = Config.refinedCoverage ? 0.45 : 0.25

    private var hazardIDs: Set<Int> = []
    private var warning = false
    private var clearStart: Double?
    private var clearCount = 0
    private var lastTime: Double?

    mutating func update(at time: Double, valid: Bool, observedIDs: Set<Int>, trackingHazard: Bool,
                         corridorClear: Bool, verified: Bool = true) -> Decision {
        let gap = lastTime.map { time - $0 }
        let continuous = gap.map { $0 > 0 && $0 <= Self.maxFrameGap } ?? true
        let a = valid && (gap.map { $0 > 0 } ?? true)
        let h = trackingHazard || !observedIDs.isEmpty
        let n = !observedIDs.isSubset(of: hazardIDs)
        if !continuous || !a || h || n || !corridorClear {
            clearStart = nil
            clearCount = 0
        }
        if a && !h && !n && corridorClear {
            clearStart = clearStart ?? time
            clearCount += 1
        }
        // Chỉ ngắt khi A đúng, không còn H hay N, và hành lang đạt S.
        let s = clearCount >= Self.clearanceFrames && clearStart.map { time - $0 >= Self.clearanceSeconds } == true
        let eligible = a && !h && !n && s
        if a || !observedIDs.isEmpty { hazardIDs = observedIDs }
        lastTime = time

        let state: State
        let reason: String
        if verified && !a {
            state = .caution
            reason = "invalid_observation"
        } else if !observedIDs.isEmpty {
            state = .warning
            reason = n ? "new_hazard" : "hazard_present"
        } else if !verified {
            state = .clear
            reason = warning ? "immediate_termination" : "no_detection"
        } else if trackingHazard {
            state = .warning
            reason = "tracked_hazard"
        } else if eligible {
            state = .clear
            reason = warning ? "verified_clearance" : "clear_corridor"
        } else {
            state = .caution
            reason = "awaiting_clearance"
        }
        warning = state == .warning || (verified && warning && state == .caution)
        return Decision(a: a, h: h, n: n, s: s, eligible: eligible, state: state, reason: reason, retainingWarning: warning)
    }
}

struct RollingAudioBudget {
    // Cửa sổ đếm thời gian phát âm, đơn vị giây.
    static let window = 10.0
    // Fixed storage for the render callback. Contiguous output is coalesced.
    private var runs = Array(repeating: (start: 0.0, end: 0.0), count: 1024)
    private var first = 0
    private var count = 0
    private(set) var totalRendered = 0.0

    mutating func record(from start: Double, to end: Double) {
        guard start.isFinite, end.isFinite, end > start else { return }
        prune(at: end)
        let last = (first + count - 1 + runs.count) % runs.count
        if count > 0, start <= runs[last].end + 0.000001 {
            totalRendered += max(0, end - max(start, runs[last].end))
            runs[last].end = max(end, runs[last].end)
        } else if count < runs.count {
            runs[(first + count) % runs.count] = (start, end)
            count += 1
            totalRendered += end - start
        }
    }

    mutating func occupied(at time: Double) -> Double {
        prune(at: time)
        var seconds = 0.0
        for offset in 0..<count {
            let run = runs[(first + offset) % runs.count]
            seconds += max(0, min(time, run.end) - max(time - Self.window, run.start))
        }
        return min(Self.window, seconds)
    }

    private mutating func prune(at time: Double) {
        while count > 0, runs[first].end <= time - Self.window {
            first = (first + 1) % runs.count
            count -= 1
        }
    }
}

struct WarningCueRequest: Equatable {
    let mode: Int
    let hazardID: Int?
    let critical: Bool
    let duration: Double
    let interval: Double
    let gain: Float
    let frequency: Float
    let pan: Float
}

struct CautionCueGate {
    private(set) var since: Double?
    private var audibleUntil = 0.0
    private var lastCue = -Double.infinity

    mutating func update(at now: Double) -> Bool {
        since = since ?? now
        if let since, now - since >= 0.20, lastCue < since, now - lastCue >= 2.5 {
            lastCue = now
            audibleUntil = now + 0.35
        }
        return now < audibleUntil
    }

    mutating func clear() {
        since = nil
        audibleUntil = 0
    }
}

struct WarningCueScheduler {
    struct Telemetry {
        var occupancyPercent = 0.0
        var renderedSeconds = 0.0
        var suppressed = 0
        var preemptions = 0
        var overrides = 0
    }

    static let defaultLimitSeconds = 2.0
    var ordinaryLimitSeconds = WarningCueScheduler.defaultLimitSeconds
    private(set) var budget = RollingAudioBudget()
    private(set) var telemetry = Telemetry()
    private(set) var cue: WarningCueRequest?
    private(set) var began = 0.0
    private(set) var ends = 0.0
    private var next = 0.0
    private var lastRequest: WarningCueRequest?
    private var nextCritical = -Double.infinity

    mutating func advance(at time: Double, request: WarningCueRequest?) {
        let newCritical = request?.critical == true && lastRequest?.critical != true && time >= nextCritical
        if let current = cue {
            if request == nil || request?.mode != current.mode || newCritical || time >= ends {
                if newCritical && time < ends { telemetry.preemptions += 1 }
                cue = nil
            }
        }
        lastRequest = request
        guard cue == nil, let request, time >= next || newCritical,
              !request.critical || time >= nextCritical else { return }
        let limit = min(10, max(0, ordinaryLimitSeconds))
        let overBudget = budget.occupied(at: time) + request.duration > limit
        if overBudget && !request.critical {
            telemetry.suppressed += 1
            next = time + 0.12
            return
        }
        if overBudget { telemetry.overrides += 1 }
        cue = request
        began = time
        ends = time + request.duration
        next = time + max(request.interval, request.duration + 0.03)
        if request.critical { nextCritical = time + max(0.08, request.duration + 0.03) }
    }

    mutating func rendered(from start: Double, to end: Double) {
        budget.record(from: start, to: end)
    }

    mutating func snapshot(at time: Double) -> Telemetry {
        telemetry.occupancyPercent = budget.occupied(at: time) * 10
        telemetry.renderedSeconds = budget.totalRendered
        return telemetry
    }
}
