import Foundation

/// All times are monotonic seconds. Only the currently owned camera is sampled.
struct DepthSourcePolicy {
    private(set) var transitionReason = ""
    private var sources: [DepthMode] = [.midas]
    private var failures: [DepthMode: Int] = [:]
    private var retryAfter: [DepthMode: Double] = [:]
    private var lastGood = 0.0
    private var lastFrame: Double?
    private var began = 0.0
    private var hazardUntil = 0.0
    private var sustainedLoad = false

    mutating func configure(lidar: Bool, calibratedStereo: Bool) {
        sources = (lidar ? [.lidar] : []) + (calibratedStereo ? [.stereo] : []) + [.midas]
        failures = [:]
        retryAfter = [:]
    }

    func preferred(hot: Bool) -> DepthMode {
        sources.first { !hot || $0 != .stereo } ?? .midas
    }

    mutating func begin(at now: Double) {
        began = now
        lastGood = now
        lastFrame = nil
        hazardUntil = now
        sustainedLoad = false
    }

    mutating func observe(at now: Double, usable: Bool, hazard: Bool, latencyMS: Double) {
        lastFrame = now
        if hazard { hazardUntil = now + 1 }
        sustainedLoad = latencyMS > 450
        if hazard || (usable && !sustainedLoad) { lastGood = now }
    }

    mutating func transition(from current: DepthMode, at now: Double, hot: Bool,
                             pressure: Bool = false, failed: Bool = false) -> DepthMode? {
        let available = sources.filter { (!hot || $0 != .stereo) &&
            failures[$0, default: 0] < 3 && now >= retryAfter[$0, default: 0] }
        let startup = current == .stereo ? 8.0 : 4.0
        let stale = lastFrame.map { now - $0 > 2 } ?? (now - began > startup)
        let poor = lastFrame != nil && now - lastGood > 2
        let stressed = pressure || (hot && current == .stereo)
        if failed || (now >= hazardUntil && (stale || poor || stressed)) {
            let next = available.first { $0 != current }
            // A stalled last-resort camera may be reopened. A low-texture scene
            // alone never warrants repeatedly restarting that same camera.
            guard next != nil || ((stale || failed) && available.contains(current)) else { return nil }
            if failed { transitionReason = "capture_failure" }
            else if pressure { transitionReason = "camera_pressure" }
            else if hot && current == .stereo { transitionReason = "thermal_pressure" }
            else if stale { transitionReason = "capture_stalled" }
            else { transitionReason = sustainedLoad ? "processing_latency" : "insufficient_coverage" }
            let count = failures[current, default: 0] + 1
            failures[current] = count
            retryAfter[current] = now + 30 * Double(count)
            return next ?? current
        }
        if now - began >= 30, now >= hazardUntil, !sustainedLoad, !stale, !poor,
           let better = available.first, let a = sources.firstIndex(of: better),
           let b = sources.firstIndex(of: current), a < b {
            transitionReason = "recovery_probe"
            return better
        }
        return nil
    }
}
