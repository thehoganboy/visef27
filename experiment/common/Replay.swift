import Foundation
#if canImport(CoreGraphics)
import CoreGraphics
#endif

struct ReplayFrame: Decodable {
    let capture_s: Double
    let delivery_s: Double
    let source: String
    let width: Int
    let height: Int
    let camera_width: Int
    let camera_height: Int
    let focal_px: Float
    let center_px: Float
    let depth: [Float?]
    let confidence: [UInt8]?
    let sigma_cm: [Float?]?
    let calibrated: Bool?
    let skew_ms: Double?
    let luminance: Double?
    let laplacian_variance: Double?
    let yaw_rad_s: Float
    let settling: Bool?
    let invalid: Bool?
}

struct ReplayOutput: Encodable {
    let timestamp: Double
    let distance_cm: Float?
    let ttc_s: Float?
    let risk: String
    let priority: Float?
    let direction: String
    let state: String
    let a: Bool
    let h: Bool
    let n: Bool
    let s: Bool
    let e: Bool
    let reason: String
    let q: Double?
    let luminance: Double?
    let laplacian_variance: Double?
    let depth_valid: Bool
    let stale: Bool
    let valid_fraction: Double
    let hazard_id: Int?
    let cue_mode: Int?
    let occupancy_percent: Double
    let suppressed: Int
    let preemptions: Int
    let overrides: Int
    let rendered_mode: Int?
    let rendered: [[Double]]
}

enum ReplayError: Error { case input, source }

@main
struct Replay {
    static func main() throws {
        let arguments = CommandLine.arguments
        if arguments.dropFirst().first == "--parameters" {
            let values: [String: Any] = [
                "critical_cm": Config.distCriticalCM, "danger_cm": Config.distDangerCM,
                "warning_cm": Config.distWarningCM, "ttc_critical_s": Config.ttcCritical,
                "ttc_warning_s": Config.ttcWarning, "ttc_epsilon": Config.ttcEpsilon,
                "approach_min_cm_s": Config.vzMinApproachCmS, "motion_history_frames": Config.motionHistoryLen,
                "quality_Y0": ObservationQuality.defaultLuma, "quality_V0": ObservationQuality.defaultVariance,
                "quality_Q_limit": ObservationQuality.degradationLimit,
                "clearance_frames": WarningTermination.clearanceFrames,
                "clearance_s": WarningTermination.clearanceSeconds,
                "clearance_max_gap_s": WarningTermination.maxFrameGap,
                "budget_window_s": RollingAudioBudget.window, "budget_limit_s": WarningCueScheduler.defaultLimitSeconds,
                "pchip_knots_raw_cm": Config.calibrationNodes.map { [$0.raw, $0.cm] }
            ]
            let data = try JSONSerialization.data(withJSONObject: values, options: [.sortedKeys])
            print(String(decoding: data, as: UTF8.self))
            return
        }
        guard arguments.count >= 2, ["B0", "B1", "B2", "B3", "B3-Q", "B3-S", "B0*"].contains(arguments[1]) else {
            throw ReplayError.input
        }
        let variant = arguments[1]
        let threshold = arguments.count > 2 ? Float(arguments[2]) ?? Config.distWarningCM : Config.distWarningCM
        let temporal = ["B2", "B3", "B3-Q", "B3-S"].contains(variant)
        let full = variant.hasPrefix("B3")
        let spatial = variant != "B0" && variant != "B0*"
        let decoder = JSONDecoder()
        let encoder = JSONEncoder()
        let midas = MiDaSSpatialAnalysis()
        var tracker = MetricObstacleTracker()
        var kinematics = KinematicsEngine()
        var coordinator = AdvisoryCoordinator()
        var arbiter = AuditoryBudgetManager()
        var termination = WarningTermination()
        var qualityGate = ObservationQualityGate()
        var scheduler = WarningCueScheduler()
        if !full { scheduler.ordinaryLimitSeconds = RollingAudioBudget.window }
        var request: WarningCueRequest?
        var requestExpires = 0.0
        var prior: Double?
        var priorMode: DepthMode?
        var previousAngle: Double?
        var cautionCue = CautionCueGate()
        var index: UInt64 = 0
        while let line = readLine() {
            let row = try decoder.decode(ReplayFrame.self, from: Data(line.utf8))
            guard (1...640).contains(row.width), (1...640).contains(row.height),
                  row.depth.count == row.width * row.height,
                  row.delivery_s >= row.capture_s, prior.map({ row.delivery_s > $0 }) ?? true else {
                throw ReplayError.input
            }
            let mode: DepthMode
            switch row.source {
            case "midas": mode = .midas
            case "lidar": mode = .lidar
            case "stereo": mode = .stereo
            default: throw ReplayError.source
            }
            var rendered: [[Double]] = []
            let renderedMode = request?.mode
            if let previous = prior, let request {
                var time = previous
                let finish = min(row.delivery_s, requestExpires)
                while time < finish {
                    scheduler.advance(at: time, request: request)
                    let next = min(finish, time + 0.005)
                    let end = min(next, scheduler.ends)
                    if scheduler.cue != nil, end > time {
                        scheduler.rendered(from: time, to: end)
                        if let last = rendered.last, abs(last[1] - time) < 0.000001 {
                            rendered[rendered.count - 1][1] = end
                        } else { rendered.append([time, end]) }
                    }
                    time = next
                }
                if finish < row.delivery_s { scheduler.advance(at: finish, request: nil) }
            }
            if mode != priorMode {
                tracker = MetricObstacleTracker()
                kinematics = KinematicsEngine()
                coordinator = AdvisoryCoordinator()
                arbiter = AuditoryBudgetManager()
                termination = WarningTermination()
                qualityGate = ObservationQualityGate()
                scheduler.advance(at: row.delivery_s, request: nil)
                previousAngle = nil
                cautionCue = CautionCueGate()
            }
            priorMode = mode
            prior = row.delivery_s
            index += 1

            let geometry = DepthGeometry(width: row.camera_width, height: row.camera_height,
                fx: row.focal_px, cx: row.center_px)
            let rgb = row.luminance.flatMap { y in row.laplacian_variance.map {
                ObservationQuality(meanLuma: y, laplacianVariance: $0)
            }}
            let values = row.depth.map { $0 ?? .nan }
            guard mode != .midas || (row.width == midas.gridW && row.height == midas.gridH) else { throw ReplayError.input }
            var frame = DepthFrame(source: mode, timestamp: row.capture_s, geometry: geometry, width: row.width,
                height: row.height, centimeters: mode == .midas ? midas.metricDepth(values) : values,
                confidence: row.confidence ?? [], detail: "replay")
            if row.invalid == true { frame.error = "invalid_recording_frame" }
            frame.stereoCalibration = row.calibrated == true ? .profileValidated : .required
            frame.stereoUncertaintyCM = row.sigma_cm?.map { $0 ?? .nan } ?? []
            let fresh = row.delivery_s - row.capture_s <= 0.75
            var observed = mode == .midas && frame.error == nil && geometry.isValid
                ? midas.evaluateSpatialEngineV8(rawDisparity: values, w: geometry.width, h: geometry.height,
                    meanLuma: Float(row.luminance ?? 128), sourceTimestamp: row.capture_s)
                : frame.spatialObservation()
            if temporal, observed.isValid, fresh {
                let tracked = tracker.update(observed.allObstacles, timestamp: row.capture_s,
                    imageSize: CGSize(width: observed.camWidth, height: observed.camHeight), yawRate: row.yaw_rad_s)
                observed.allObstacles = tracked.observations
                observed.primaryTrackID = tracked.observations.first {
                    $0.x == observed.x && $0.y == observed.y && $0.distCM == observed.distCM
                }?.id
            }
            let risk = (temporal ? kinematics : KinematicsEngine()).compute(obstacleResult: observed, frameId: index,
                timestamp: row.capture_s, aeSettleRemaining: row.settling == true ? 1 : 0, imuYawRateRadS: row.yaw_rad_s)
            let sectors = frame.fiveSectorP10
            let coverage = observed.isValid && !observed.spatialBins.isEmpty &&
                observed.spatialBins.filter(\.isValid).count * 4 >= observed.spatialBins.count
            let valid = full && variant != "B3-Q"
                ? qualityGate.permits(source: mode, rgb: rgb, age: row.delivery_s - row.capture_s,
                    yawRate: row.yaw_rad_s, wellSupported: coverage, settling: row.settling == true, stereoSkewMS: row.skew_ms, at: row.capture_s)
                : observed.isValid && fresh
            var advisory = coordinator.decide(source: mode, observation: observed, risk: risk,
                now: row.delivery_s, yawRate: row.yaw_rad_s, previousAngle: previousAngle)
            let stop = confirmedStop(observed, kinematics: risk, advisory: advisory)
            let decision: WarningTermination.Decision
            var candidate: BudgetDecision?
            if full, fresh, observed.isValid {
                decision = termination.evaluate(at: row.capture_s, observation: observed, kinematics: risk,
                    advisory: advisory, valid: valid, sectors: sectors, verified: variant != "B3-S")
                if (valid && decision.state != .caution) || stop {
                    if variant != "B3-S" || decision.state != .clear {
                        candidate = arbiter.coordinate(obstacleResult: observed, kinematicsResult: risk, advisory: advisory)
                    }
                } else {
                    advisory = DirectionalAdvisory(state: "UNAVAILABLE")
                    if observed.isValid && !observed.isZeroLuxBlind && observed.allObstacles.contains(where: { $0.distCM.isFinite && $0.distCM > 0 && $0.distCM < Config.distDangerCM }) {
                        candidate = arbiter.coordinate(obstacleResult: observed, kinematicsResult: risk)
                    }
                }
            } else if full {
                decision = termination.update(at: row.capture_s, valid: false, observedIDs: [],
                    trackingHazard: false, corridorClear: false, verified: variant != "B3-S")
                advisory = DirectionalAdvisory(state: "UNAVAILABLE")
            } else {
                let candidates = spatial ? Array(sectors[1...3]) : sectors
                let near = candidates.compactMap { $0 }.min() ?? .infinity
                let component = spatial && observed.allObstacles.contains { abs($0.pan) <= 0.25 && $0.distCM < threshold }
                let hazard = fresh && (near < threshold || component || (temporal && risk.primaryTTC <= Config.ttcWarning) ||
                    (spatial && (observed.isOverheadHazard || observed.isDropOffHazard)))
                decision = termination.update(at: row.capture_s, valid: valid, observedIDs: hazard ? [1] : [],
                    trackingHazard: temporal && risk.hazardState == "COASTING_HAZARD",
                    corridorClear: (sectors[2] ?? 0) >= threshold, verified: false)
                if !spatial {
                    advisory = DirectionalAdvisory(state: hazard ? "STOP" : valid ? "AVAILABLE" : "UNAVAILABLE",
                        angleDeg: hazard || !valid ? nil : 0)
                }
                if hazard {
                    let critical = near < Config.distCriticalCM || stop
                    candidate = BudgetDecision(isActive: true, pan: spatial ? observed.pan : 0,
                        proximity: critical ? 1 : 0.5, distCM: near, ttc: risk.primaryTTC, priorityScore: 1,
                        volumeFactor: 1, safeDirection: "NONE", cueMode: "SHARP_PING",
                        threatLevel: critical ? "CRITICAL" : "WARNING", suppressedCount: 0)
                }
            }
            if let candidate, candidate.isActive {
                request = candidate.renderRequest
                if request?.hazardID == nil, let id = observed.primaryTrackID, let cue = request {
                    request = WarningCueRequest(mode: cue.mode, hazardID: id, critical: cue.critical,
                        duration: cue.duration, interval: cue.interval, gain: cue.gain, frequency: cue.frequency, pan: cue.pan)
                }
                cautionCue.clear()
            } else if full && advisory.status == .unavailable {
                request = cautionCue.update(at: row.delivery_s)
                    ? WarningCueRequest(mode: 2, hazardID: nil, critical: false, duration: 0.12,
                        interval: 2.5, gain: 0.35, frequency: Config.faultToneFreqHi, pan: 0) : nil
            } else {
                request = nil
                cautionCue.clear()
            }
            requestExpires = row.delivery_s + 0.75
            previousAngle = advisory.status == .available ? advisory.angleDeg : nil
            let direction = advisory.status == .stop ? "stop" : previousAngle.map {
                abs($0) <= 5 ? "forward" : ($0 < 0 ? "left" : "right")
            } ?? "withheld"
            let audio = scheduler.snapshot(at: row.delivery_s)
            let distance = candidate?.distCM ?? observed.distCM
            let ttc = candidate?.ttc ?? risk.primaryTTC
            let output = ReplayOutput(timestamp: row.delivery_s, distance_cm: distance.isFinite ? distance : nil,
                ttc_s: ttc.isFinite ? ttc : nil, risk: DistanceRisk.classify(distance).rawValue,
                priority: candidate?.priorityScore, direction: direction, state: decision.state.rawValue,
                a: decision.a, h: decision.h, n: decision.n, s: decision.s, e: decision.eligible, reason: decision.reason,
                q: rgb?.degradation(), luminance: row.luminance, laplacian_variance: row.laplacian_variance,
                depth_valid: observed.isValid, stale: !fresh, valid_fraction: frame.coverage, hazard_id: request?.hazardID,
                cue_mode: request?.mode, occupancy_percent: audio.occupancyPercent, suppressed: audio.suppressed,
                preemptions: audio.preemptions, overrides: audio.overrides, rendered_mode: renderedMode, rendered: rendered)
            print(String(decoding: try encoder.encode(output), as: UTF8.self))
        }
    }
}
