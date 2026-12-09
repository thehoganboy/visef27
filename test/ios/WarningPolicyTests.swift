import Foundation

@main
struct WarningPolicyTests {
    static func main() {
        for (distance, classification) in [(29.9, DistanceRisk.critical), (30, .danger), (69.9, .danger),
                                           (70, .warning), (149.9, .warning), (150, .clear), (.nan, .unknown)] {
            precondition(DistanceRisk.classify(Float(distance)) == classification)
        }
        let curve = PchipInterpolator(nodes: Config.calibrationNodes)
        precondition(Config.calibrationNodes.count == 11)
        for (raw, distance) in Config.calibrationNodes {
            precondition(abs(curve.measure(raw) - distance) < 0.0001)
        }
        precondition(curve.measure(134).isNaN && curve.measure(1201).isNaN)
        let flat = ObservationQuality.measure(width: 30, height: 40) { _, _ in 100 }!
        let covered = ObservationQuality.measure(width: 30, height: 40) { _, _ in 0 }!
        let sharp = ObservationQuality.measure(width: 30, height: 40) { x, y in (x + y) % 2 == 0 ? 60 : 150 }!
        precondition(flat.laplacianVariance == 0 && flat.degradation() == 1)
        precondition(covered.meanLuma == 0 && covered.degradation() == 1 && sharp.degradation() == 0)
        func accepts(_ source: DepthMode = .midas, _ rgb: ObservationQuality = sharp, age: Double = 0.05,
                     yaw: Float = 0, support: Bool = true, skew: Double? = nil) -> Bool {
            ObservationQuality.permits(source: source, rgb: rgb, age: age, yawRate: yaw, wellSupported: support,
                                       settling: false, stereoSkewMS: skew)
        }
        precondition(accepts() && !accepts(.midas, covered) && accepts(.midas, flat))
        precondition(accepts(.lidar, covered, yaw: 0.5))
        precondition(accepts(.lidar, covered) && !accepts(.stereo, sharp, skew: 10))
        precondition(!accepts(age: 0.8) && accepts(yaw: 0.5) && !accepts(support: false))


        var qualityGate = ObservationQualityGate()
        func quality(_ time: Double, _ rgb: ObservationQuality = sharp, age: Double = 0.05,
                     supported: Bool = true, yaw: Float = 0.35) -> Bool {
            qualityGate.permits(source: .midas, rgb: rgb, age: age, yawRate: yaw,
                wellSupported: supported, settling: false, stereoSkewMS: nil, at: time)
        }
        // Đi bộ, rung nhẹ, quay máy và ảnh ít tương phản vẫn có độ sâu hiện tại.
        for i in 0..<20 { precondition(quality(1 + Double(i) * 0.05, flat, yaw: 0.1 + Float(i) * 0.03)) }
        let dim = ObservationQuality(meanLuma: 8, laplacianVariance: 1)
        precondition(quality(2, dim))
        precondition(quality(2.05, covered) && quality(2.1, sharp))
        precondition(quality(2.15, covered) && quality(2.25, covered) && quality(2.35, covered))
        precondition(!quality(2.50, covered))
        precondition(quality(2.55, sharp))
        precondition(!quality(2.60, sharp, age: 0.8))
        precondition(!quality(2.65, flat, supported: false))
        precondition(quality(2.70, sharp))
        precondition(!ObservationQuality.permits(source: .stereo, rgb: sharp, age: 0.05,
            yawRate: 0.2, wellSupported: true, settling: false, stereoSkewMS: 10))

        precondition(quality(3.0, covered))
        precondition(!quality(3.32, covered), "Slow frames must not renew the dim-image grace period")
        precondition(quality(3.64, sharp))

        var termination = WarningTermination()
        func advance(_ t: Double, ids: Set<Int> = [], valid: Bool = true,
                     tracking: Bool = false, clear: Bool = true) -> WarningTermination.Decision {
            termination.update(at: t, valid: valid, observedIDs: ids, trackingHazard: tracking, corridorClear: clear)
        }
        precondition(advance(1, ids: [1]).n)
        let disappeared = advance(1.05, tracking: true)
        precondition(disappeared.h && disappeared.state == .warning && !disappeared.eligible)
        precondition(advance(1.10, tracking: true).state == .warning)
        precondition(advance(1.15, ids: [1]).state == .warning)
        precondition(advance(1.20, valid: false).state == .caution)
        precondition(!advance(1.24, valid: false).eligible)
        precondition(!advance(1.30).eligible && !advance(1.36).eligible)
        precondition(advance(1.40, ids: [2]).n)
        precondition(!advance(1.45).eligible)
        precondition(!advance(1.70, valid: false).eligible)
        precondition(!advance(1.80).eligible && !advance(1.86).eligible)
        let cleared = advance(1.92)
        precondition(cleared.a && !cleared.h && !cleared.n && cleared.s && cleared.eligible)
        precondition(cleared.reason == "verified_clearance")

        var occupancy = RollingAudioBudget()
        occupancy.record(from: 1, to: 3)
        occupancy.record(from: 2, to: 4)
        occupancy.record(from: 5, to: 5.5)
        precondition(abs(occupancy.occupied(at: 12) - 2.5) < 0.00001)
        precondition(abs(occupancy.totalRendered - 3.5) < 0.00001)
        precondition(occupancy.occupied(at: 15.5) == 0)
        var scheduler = WarningCueScheduler()
        scheduler.ordinaryLimitSeconds = 0.05
        let soft = WarningCueRequest(mode: 0, hazardID: 1, critical: false, duration: 0.05,
                                     interval: 0.35, gain: 1, frequency: 300, pan: 0)
        let urgent = WarningCueRequest(mode: 0, hazardID: 2, critical: true, duration: 0.05,
                                       interval: 0.08, gain: 1, frequency: 500, pan: 0)
        scheduler.advance(at: 0, request: soft)
        precondition(scheduler.cue == soft)
        scheduler.rendered(from: 0, to: 0.05)
        scheduler.advance(at: 0.4, request: soft)
        precondition(scheduler.cue == nil && scheduler.telemetry.suppressed == 1)
        scheduler.advance(at: 0.41, request: urgent)
        precondition(scheduler.cue == urgent && scheduler.telemetry.overrides == 1)
        scheduler.rendered(from: 0.41, to: 0.43)
        scheduler.advance(at: 0.43, request: nil)
        precondition(scheduler.cue == nil && abs(scheduler.snapshot(at: 0.43).occupancyPercent - 0.7) < 0.00001)
        var preemption = WarningCueScheduler()
        preemption.advance(at: 0, request: soft)
        preemption.advance(at: 0.01, request: urgent)
        precondition(preemption.cue == urgent && preemption.telemetry.preemptions == 1)
        print("Warning policy regressions passed")
    }
}
