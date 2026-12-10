// HorusEyes 2.0 — KinematicsEngine.swift
// ════════════════════════════════════════════════════════════════════════════════
// Real-Time Kinematics & Time-To-Collision (TTC) Engine with Ego-Motion Compensation
// ════════════════════════════════════════════════════════════════════════════════

import Foundation

struct SectorThreat {
    let name: String            // "LEFT", "CENTER", "RIGHT"
    let distCM: Float
    let velocityZ: Float        // cm/s (positive = approaching)
    let ttc: Float              // seconds, Float.infinity if safe
    let threatLevel: String     // "CRITICAL", "WARNING", "SAFE"
}

struct KinematicsResult {
    let primaryTTC: Float
    let primaryVelocityZ: Float
    let threats: [String: SectorThreat]
    let safeDirection: String   // "STOP", "NONE"
    let isEvading: Bool
    var threatLevel: String     // "CRITICAL", "WARNING", "SAFE", "UNRESOLVED_HAZARD"
    let guidanceState: String
    var hazardState: String     // "INITIALIZING", "OBSERVED_HAZARD", "COASTING_HAZARD", "LOST_UNRESOLVED", "OBSERVED_LOW_RISK"
    let lostUnresolvedTimestamp: Double
    let timestamp: Double
    var perObjectTTC: [Int: Float]? = nil
    var crossingIDs: Set<Int> = []
    var perObjectVelocity: [Int: Float] = [:]

    func candidates(in observation: ObstacleDetectionResult) -> [SingleObstacle] {
        guard perObjectTTC != nil else { return observation.allObstacles }
        return observation.allObstacles + observation.motionCandidates.filter {
            ttc(for: $0, in: observation) <= Config.ttcWarning
        }
    }

    func ttc(for object: SingleObstacle, in observation: ObstacleDetectionResult) -> Float {
        if let perObjectTTC {
            return (crossingIDs.contains(object.id) || walkingCorridorIntersects(object, in: observation)) ? perObjectTTC[object.id] ?? .infinity : .infinity
        }
        return object.pan == observation.pan && object.distCM == observation.distCM ? primaryTTC : .infinity
    }
}

final class KinematicsEngine {
    // Sliding History for Primary Obstacle (N = 8)
    private var historyT: [Double] = []
    private var historyD: [Float] = []
    private var historyPan: [Float] = []
    private let historyCapacity = Config.motionHistoryLen

    // Track State
    private var lastFrameId: UInt64 = 0
    private var lastPrimaryTrackID: Int?
    private var smoothedVz: Float = 0.0
    private var lastSafeDirection: String = "NONE"
    private var cachedResult: KinematicsResult?

    // Directive 01B-A++ Task P0-F01 & P1-F02: Cross-platform Hazard Coasting, Watchdog & Safe-State Semantics
    private var lastSeenTimestamp: Double = 0.0
    private var lastHazardDist: Float = 250.0
    private var lastThreatLevel: String = "UNKNOWN"
    private var clearCorridorFrames: Int = 0
    private var lostUnresolvedTimestamp: Double = 0.0
    private let coastingDurationSec: Double = 0.60
    private var hazardState: String = "INITIALIZING"

    private struct RangeHistory {
        var times: [Double] = []
        var ranges: [Float] = []
        var pan: Float = 0
        var previousPan: Float?
        var velocity: Float = 0
    }
    private var objectHistory: [Int: RangeHistory] = [:]

    private static let minimumPanGate: Float = 0.15
    private static let maxPanPerSecond: Float = Config.refinedTTC ? 0.8 : 0
    private static let crossingHorizon = 0.5
    static let trackLifetime = Config.refinedTTC ? 0.45 : 0.25 // Match MetricObstacleTracker reassociation.

    func resetMultiHistory() { objectHistory.removeAll() }

    init() {}

    // Bản thường giữ nguyên TTC cũ; multi tính riêng theo ID đã tracking.
    func compute(
        obstacleResult: ObstacleDetectionResult, frameId: UInt64, timestamp: Double,
        aeSettleRemaining: Int, userWalkSpeedCmS: Float = Config.userWalkSpeedCmS,
        imuYawRateRadS: Float = 0.0, multiObject: Bool = false
    ) -> KinematicsResult {
        var result = computeLegacy(obstacleResult: obstacleResult, frameId: frameId, timestamp: timestamp,
            aeSettleRemaining: aeSettleRemaining, userWalkSpeedCmS: userWalkSpeedCmS, imuYawRateRadS: imuYawRateRadS)
        guard multiObject else { objectHistory.removeAll(); return result }
        result.perObjectTTC = [:]
        guard obstacleResult.isValid, !obstacleResult.isZeroLuxBlind, timestamp.isFinite,
              abs(imuYawRateRadS) < 0.15, aeSettleRemaining == 0 else {
            objectHistory.removeAll()
            return result
        }
        let current = obstacleResult.allObstacles + obstacleResult.motionCandidates
        objectHistory = objectHistory.filter { id, history in
            if !Config.refinedTTC && !current.contains(where: { $0.id == id }) { return false }
            guard let last = history.times.last else { return false }
            let gap = timestamp - last
            return gap > 0 && gap <= Self.trackLifetime
        }
        for object in current where object.id > 0 && object.distCM.isFinite && object.distCM > 0 {
            var h = objectHistory[object.id] ?? RangeHistory()
            if let last = h.times.last, abs(h.pan - object.pan) > max(Self.minimumPanGate, Float(timestamp - last) * Self.maxPanPerSecond) {
                h = RangeHistory()
            }
            let priorTime = h.times.last
            let priorPan = h.pan
            let olderPan = h.previousPan
            h.previousPan = priorTime == nil ? nil : priorPan
            h.times.append(timestamp)
            h.ranges.append(object.distCM)
            h.pan = object.pan
            if h.times.count > Config.motionHistoryLen {
                h.times.removeFirst()
                h.ranges.removeFirst()
            }
            if let velocity = Self.approachRate(times: h.times, ranges: h.ranges) {
                h.velocity = h.velocity > 0 ? Config.velocitySmoothing * velocity + (1 - Config.velocitySmoothing) * h.velocity : velocity
                let ttc = object.distCM / max(h.velocity, Config.ttcEpsilon)
                result.perObjectTTC?[object.id] = ttc
                if Config.refinedTTC, let priorTime, let olderPan, ttc <= Config.ttcWarning,
                   abs(olderPan) > abs(priorPan), abs(priorPan) > abs(object.pan),
                   olderPan * object.pan > 0 {
                    let horizon = min(Double(ttc), Self.crossingHorizon)
                    let olderTime = h.times[h.times.count - 3]
                    let speed = min(Double(abs(object.pan - priorPan)) / (timestamp - priorTime),
                                    Double(abs(priorPan - olderPan)) / (priorTime - olderTime))
                    let panTravel = (object.pan > 0 ? -speed : speed) * horizon
                    let offset = panTravel * Double(obstacleResult.camWidth) / 2
                    if walkingCorridorIntersects(object, in: obstacleResult, lateralSweepPixels: offset) {
                        result.crossingIDs.insert(object.id)
                    }
                }
                result.perObjectVelocity[object.id] = h.velocity
            } else {
                h.velocity = 0
            }
            objectHistory[object.id] = h
        }
        let dynamic = current.filter { result.ttc(for: $0, in: obstacleResult) <= Config.ttcWarning }
        if dynamic.contains(where: { result.ttc(for: $0, in: obstacleResult) <= Config.ttcCritical }) {
            result.threatLevel = "CRITICAL"
            result.hazardState = "OBSERVED_HAZARD"
        } else if !dynamic.isEmpty && result.threatLevel != "CRITICAL" {
            result.threatLevel = "WARNING"
            result.hazardState = "OBSERVED_HAZARD"
        }
        return result
    }

    private func computeLegacy(
        obstacleResult: ObstacleDetectionResult,
        frameId: UInt64,
        timestamp: Double,
        aeSettleRemaining: Int,
        userWalkSpeedCmS: Float = Config.userWalkSpeedCmS,
        imuYawRateRadS: Float = 0.0
    ) -> KinematicsResult {
        // True perception failure: invalid observation or complete zero-lux blindness
        guard obstacleResult.isValid && !obstacleResult.isZeroLuxBlind else {
            historyT.removeAll(); historyD.removeAll(); historyPan.removeAll(); smoothedVz = 0
            return KinematicsResult(primaryTTC: .infinity, primaryVelocityZ: 0, threats: [:],
                safeDirection: "STOP", isEvading: false, threatLevel: "SENSOR_FAULT",
                guidanceState: "PERCEPTION_UNAVAILABLE", hazardState: "SENSOR_FAULT",
                lostUnresolvedTimestamp: lostUnresolvedTimestamp, timestamp: timestamp)
        }

        // P0-C: Decouple local observability from coarse primary TTC distance.
        // If perception is valid but primary object distance is missing/nonfinite,
        // do not compute velocity/TTC, but do NOT classify as total SENSOR_FAULT.
        guard obstacleResult.distCM.isFinite && obstacleResult.distCM > 0 else {
            historyT.removeAll(); historyD.removeAll(); historyPan.removeAll(); smoothedVz = 0
            lastFrameId = frameId

            let isOverhead = obstacleResult.isOverheadHazard || obstacleResult.modeText == "OVERHEAD" || obstacleResult.allObstacles.contains(where: { $0.modeText == "OVERHEAD" })
            let isDropOff = obstacleResult.isDropOffHazard || obstacleResult.modeText == "DROP_OFF" || obstacleResult.allObstacles.contains(where: { $0.modeText == "DROP_OFF" })

            let zC = obstacleResult.sectorDists["CENTER"] ?? .nan
            let zL = obstacleResult.sectorDists["LEFT"] ?? .nan
            let zR = obstacleResult.sectorDists["RIGHT"] ?? .nan

            let threatLevel: String
            let safeDirection: String
            let guidanceState: String
            let hState: String

            if isOverhead || isDropOff {
                threatLevel = "CRITICAL"
                safeDirection = "STOP"
                guidanceState = "HAZARD_IMMEDIATE"
                hState = "ACTIVE_HAZARD"
            } else if (zC.isFinite && zC < 40.0) || (zL.isFinite && zL < 30.0) || (zR.isFinite && zR < 30.0) {
                threatLevel = "CRITICAL"
                safeDirection = "STOP"
                guidanceState = "HAZARD_IMMEDIATE"
                hState = "ACTIVE_HAZARD"
            } else if (zC.isFinite && zC < 80.0) || (zL.isFinite && zL < 60.0) || (zR.isFinite && zR < 60.0) {
                threatLevel = "WARNING"
                safeDirection = "NONE"
                guidanceState = "CLEARANCE_RESTRICTED"
                hState = "ACTIVE_HAZARD"
            } else {
                threatLevel = "SAFE"
                safeDirection = "FORWARD"
                guidanceState = "NORMAL_CLEAR"
                hState = "CLEAR"
            }

            let res = KinematicsResult(
                primaryTTC: .infinity, primaryVelocityZ: 0, threats: [:],
                safeDirection: safeDirection, isEvading: false, threatLevel: threatLevel,
                guidanceState: guidanceState, hazardState: hState,
                lostUnresolvedTimestamp: lostUnresolvedTimestamp, timestamp: timestamp
            )
            cachedResult = res
            return res
        }
        // Reset range-rate fitting when the raw primary measurement changes track.
        if abs(imuYawRateRadS) > 0.15 || aeSettleRemaining > 0 ||
           ((lastPrimaryTrackID != nil || obstacleResult.primaryTrackID != nil)
            && lastPrimaryTrackID != obstacleResult.primaryTrackID) ||
           (historyT.last.map { timestamp - $0 > 1 || timestamp <= $0 } ?? false) ||
           (historyPan.last.map { abs(obstacleResult.pan - $0) > 0.15 } ?? false) {
            historyT.removeAll(); historyD.removeAll(); historyPan.removeAll(); smoothedVz = 0
        }
        lastPrimaryTrackID = obstacleResult.primaryTrackID
        // Guard against duplicate frames or flash AE settling window
        if frameId <= lastFrameId {
            if let cached = cachedResult {
                return cached
            }
        }
        lastFrameId = frameId

        let distZ = obstacleResult.distCM
        let pan = obstacleResult.pan

        let reliableFrame = obstacleResult.primaryTrackID != nil && abs(imuYawRateRadS) < 0.15
            && aeSettleRemaining == 0
        if reliableFrame {
            historyT.append(timestamp)
            historyD.append(distZ)
            historyPan.append(pan)
            if historyT.count > historyCapacity {
                historyT.removeFirst()
                historyD.removeFirst()
                historyPan.removeFirst()
            }
        }

        let approach = reliableFrame ? Self.approachRate(times: historyT, ranges: historyD) : nil
        let primaryEstimate: Float
        if let approach {
            let alpha = Config.velocitySmoothing
            smoothedVz = smoothedVz > 0 ? alpha * approach + (1 - alpha) * smoothedVz : approach
            primaryEstimate = distZ / max(smoothedVz, Config.ttcEpsilon)
        } else {
            smoothedVz = 0
            primaryEstimate = .infinity
        }
        var primaryTTC = primaryEstimate
        let effectiveVz = smoothedVz

        // Threat level determination
        let threatLevel: String
        if distZ < Config.distCriticalCM || primaryTTC <= Config.ttcCritical {
            threatLevel = "CRITICAL"
        } else if distZ < Config.distDangerCM || primaryTTC <= Config.ttcWarning {
            threatLevel = "WARNING"
        } else if distZ < Config.distWarningCM {
            threatLevel = "WARNING"
        } else {
            threatLevel = "SAFE"
        }

        // 3-Sector Threat Analysis
        let distL = obstacleResult.sectorDists["LEFT"] ?? .nan
        let distC = obstacleResult.sectorDists["CENTER"] ?? .nan
        let distR = obstacleResult.sectorDists["RIGHT"] ?? .nan

        let vzL = (pan < -0.20) ? smoothedVz : 0.0
        let vzC = (abs(pan) <= 0.20) ? effectiveVz : 0.0
        let vzR = (pan > 0.20) ? smoothedVz : 0.0

        let ttcL = (vzL > Config.vzMinApproachCmS && primaryTTC.isFinite) ? distL / vzL : Float.infinity
        let ttcC = (vzC > Config.vzMinApproachCmS && primaryTTC.isFinite) ? distC / vzC : Float.infinity
        let ttcR = (vzR > Config.vzMinApproachCmS && primaryTTC.isFinite) ? distR / vzR : Float.infinity

        let threatL = SectorThreat(
            name: "LEFT", distCM: distL, velocityZ: vzL, ttc: ttcL,
            threatLevel: sectorThreatLevel(dist: distL, ttc: ttcL)
        )
        let threatC = SectorThreat(
            name: "CENTER", distCM: distC, velocityZ: vzC, ttc: ttcC,
            threatLevel: sectorThreatLevel(dist: distC, ttc: ttcC)
        )
        let threatR = SectorThreat(
            name: "RIGHT", distCM: distR, velocityZ: vzR, ttc: ttcR,
            threatLevel: sectorThreatLevel(dist: distR, ttc: ttcR)
        )

        let threats: [String: SectorThreat] = [
            "LEFT": threatL,
            "CENTER": threatC,
            "RIGHT": threatR
        ]

        // Safe Direction Selection with Hysteresis
        let safeDir: String
        let guidanceState: String

        if distC < Config.distCriticalCM && distL < Config.distCriticalCM && distR < Config.distCriticalCM {
            safeDir = "STOP"
            guidanceState = "HAZARD_BLOCKED (STOP)"
        } else if obstacleResult.allObstacles.count > 0 || distC < Config.distWarningCM {
            safeDir = "NONE"
            guidanceState = "HAZARD_DETECTED"
        } else {
            safeDir = "NONE"
            guidanceState = "PATH_UNVERIFIED"
        }
        lastSafeDirection = safeDir

        // Directive 01B-A+ Task A+1: Không triệt tiêu cảnh báo chỉ vì quay camera/IMU pan.
        let isEvading = false

        // Directive 01B-A++ Task P0-01: Cross-Platform Hazard Coasting & Expiration State Machine
        var activeThreatLevel = threatLevel
        var activeGuidanceState = guidanceState

        if obstacleResult.allObstacles.count > 0 && activeThreatLevel != "SAFE" {
            hazardState = "OBSERVED_HAZARD"
            clearCorridorFrames = 0
            lostUnresolvedTimestamp = 0.0
            lastThreatLevel = activeThreatLevel
            lastHazardDist = distZ
            lastSeenTimestamp = timestamp
        } else {
            let elapsedSinceLoss = (lastSeenTimestamp > 0.0) ? (timestamp - lastSeenTimestamp) : 999.0
            if (lastThreatLevel == "CRITICAL" || lastThreatLevel == "WARNING") && lastHazardDist <= 80.0 {
                if elapsedSinceLoss <= coastingDurationSec {
                    // COASTING_HAZARD: retain confirmed threat level (CRITICAL stays CRITICAL!)
                    hazardState = "COASTING_HAZARD"
                    activeThreatLevel = lastThreatLevel
                    activeGuidanceState = "HAZARD_DETECTED"
                } else {
                    // Coasting expired: do NOT automatically report SAFE!
                    let centerBins = obstacleResult.spatialBins.filter { abs($0.angleCenter) <= 5 }
                    let secCenterClear = distC >= Config.distWarningCM && (centerBins.isEmpty
                        ? abs(imuYawRateRadS) < 0.15 && obstacleResult.sectorDists.values.allSatisfy { $0 >= Config.distWarningCM }
                        : centerBins.allSatisfy { $0.isValid && $0.distCM >= Config.distWarningCM })
                    let secLeftClear = distL >= 150.0
                    let secRightClear = distR >= 150.0

                    if secCenterClear && aeSettleRemaining == 0 {
                        clearCorridorFrames += 1
                    } else {
                        clearCorridorFrames = 0
                    }

                    if clearCorridorFrames >= 3 {
                        hazardState = "OBSERVED_LOW_RISK"
                        activeThreatLevel = "SAFE"
                        activeGuidanceState = "NO_HAZARD_DETECTED_IN_OBSERVED_REGION"
                        lastThreatLevel = "SAFE"
                        lastSeenTimestamp = 0.0
                        lostUnresolvedTimestamp = 0.0
                    } else {
                        hazardState = "LOST_UNRESOLVED"
                        activeThreatLevel = "UNRESOLVED_HAZARD"
                        activeGuidanceState = "PATH_UNRESOLVED"
                        if lostUnresolvedTimestamp == 0.0 {
                            lostUnresolvedTimestamp = timestamp
                        }
                    }
                }
            } else {
                let centerBins = obstacleResult.spatialBins.filter { abs($0.angleCenter) <= 5 }
                    let secCenterClear = distC >= Config.distWarningCM && (centerBins.isEmpty
                        ? abs(imuYawRateRadS) < 0.15 && obstacleResult.sectorDists.values.allSatisfy { $0 >= Config.distWarningCM }
                        : centerBins.allSatisfy { $0.isValid && $0.distCM >= Config.distWarningCM })
                let secLeftClear = distL >= 150.0
                let secRightClear = distR >= 150.0

                if secCenterClear && aeSettleRemaining == 0 {
                    clearCorridorFrames = min(100, clearCorridorFrames + 1)
                } else {
                    clearCorridorFrames = 0
                }

                if clearCorridorFrames >= 3 {
                    hazardState = "OBSERVED_LOW_RISK"
                    activeThreatLevel = "SAFE"
                    activeGuidanceState = "NO_HAZARD_DETECTED_IN_OBSERVED_REGION"
                } else {
                    hazardState = "INITIALIZING"
                    activeThreatLevel = "UNKNOWN"
                    activeGuidanceState = "PATH_UNVERIFIED"
                }
                lastThreatLevel = activeThreatLevel
                lastSeenTimestamp = 0.0
                lostUnresolvedTimestamp = 0.0
            }
        }

        if hazardState == "COASTING_HAZARD" || hazardState == "LOST_UNRESOLVED" { primaryTTC = .infinity }
        let result = KinematicsResult(
            primaryTTC: primaryTTC,
            primaryVelocityZ: smoothedVz,
            threats: threats,
            safeDirection: safeDir,
            isEvading: isEvading,
            threatLevel: activeThreatLevel,
            guidanceState: activeGuidanceState,
            hazardState: hazardState,
            lostUnresolvedTimestamp: lostUnresolvedTimestamp,
            timestamp: timestamp
        )

        cachedResult = result
        return result
    }

    static func approachRate(times: [Double], ranges: [Float]) -> Float? {
        let count = times.count
        guard count >= 3, count == ranges.count, let start = times.first, let last = times.last,
              last - start >= 0.08, ranges.allSatisfy({ $0.isFinite && $0 > 0 }) else { return nil }
        func median(_ values: [Double]) -> Double {
            let sorted = values.sorted()
            return (sorted[(sorted.count - 1) / 2] + sorted[sorted.count / 2]) / 2
        }

        // A repeated median limits the influence of a single misassociated range sample.
        var localSlopes: [Double] = []
        for i in times.indices {
            var slopes: [Double] = []
            for j in times.indices where abs(times[j] - times[i]) >= 0.015 {
                slopes.append(Double(ranges[j] - ranges[i]) / (times[j] - times[i]))
            }
            if !slopes.isEmpty { localSlopes.append(median(slopes)) }
        }
        guard localSlopes.count == count else { return nil }
        let slope = median(localSlopes)
        guard slope < -Double(Config.vzMinApproachCmS) else { return nil }
        let intercept = median(times.indices.map { Double(ranges[$0]) - slope * (times[$0] - start) })
        let tolerance = max(4.0, intercept * 0.06)
        let good = times.indices.filter { abs(Double(ranges[$0]) - intercept - slope * (times[$0] - start)) <= tolerance }
        guard good.count >= count - count / 4, good.last == count - 1,
              let firstGood = good.first, last - times[firstGood] >= 0.08 else { return nil }
        return Float(-slope)
    }

    private func sectorThreatLevel(dist: Float, ttc: Float) -> String {
        if dist < Config.distCriticalCM || ttc <= Config.ttcCritical {
            return "CRITICAL"
        } else if dist < Config.distDangerCM || ttc <= Config.ttcWarning {
            return "WARNING"
        } else {
            return "SAFE"
        }
    }

    private func computeSectorSafetyScore(medianDist: Float, ttc: Float, maxVz: Float) -> Float {
        let w1 = Config.safetyWClearance
        let w2 = Config.safetyWTtc
        let w3 = Config.safetyWVz

        let cDist = min(1.0, max(0.0, medianDist / 250.0))
        let sClearance = cDist

        let sTtcThreat: Float
        if ttc.isFinite && ttc > 0.0 {
            sTtcThreat = min(1.0, max(0.0, (1.0 / max(ttc, 0.2)) / 5.0))
        } else {
            sTtcThreat = 0.0
        }

        let sVzPenalty = min(1.0, max(0.0, max(0.0, maxVz) / 100.0))
        let rawScore = w1 * sClearance - w2 * sTtcThreat - w3 * sVzPenalty
        return min(1.0, max(0.0, rawScore))
    }
}
