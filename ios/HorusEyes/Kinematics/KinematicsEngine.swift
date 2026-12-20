import Foundation

struct SectorThreat {
    let name: String
    let distCM: Float
    let velocityZ: Float
    let ttc: Float
    let threatLevel: String
}

struct KinematicsResult {
    var primaryTTC: Float = .infinity
    var primaryVelocityZ: Float = 0
    var threats: [String: SectorThreat] = [:]
    var safeDirection = "NONE"
    var isEvading = false
    var threatLevel = "UNKNOWN"
    var guidanceState = "PATH_UNVERIFIED"
    var obstacleTTCs: [Int: Float] = [:]
    var obstacleVzs: [Int: Float] = [:]
    var obstacleThreats: [Int: String] = [:]
    var frameTimestamp: Double? = nil
    var hazardEvidence: [Int:[String:Any]] = [:]
    var trackedObstacles: [SingleObstacle] = []
}

final class KinematicsEngine {
    private struct Track {
        var obstacle: SingleObstacle
        var times: [Double] = []
        var distances: [Float] = []
        var velocity: Float = 0
        var motion = HazardPolicy.MotionEstimate()
        var missing = 0
    }
    private var tracks: [Int: Track] = [:]
    private var nextID = 1
    private var lastFrameID: UInt64?
    private var lastMeasurementBasis: String?
    private var lastMeasurement: Double?
    private var cached: KinematicsResult?

    // Classify every candidate before any auditory score is applied.
    static func threat(distance: Float, ttc: Float) -> String {
        HazardPolicy.classify(distance,ttc)
    }

    func compute(
        obstacleResult: ObstacleDetectionResult, frameId: UInt64, timestamp: Double,
        aeSettleRemaining: Int, userWalkSpeedCmS: Float = Config.userWalkSpeedCmS,
        imuYawRateRadS: Float = 0, measurementTimestamp: Double? = nil,
        measurementTimestampBasis: String = "CALLER_SUPPLIED_UNVERIFIED"
    ) -> KinematicsResult {
        guard timestamp.isFinite else { return cached ?? KinematicsResult() }
        if let previous = cached, let at = previous.frameTimestamp,
            timestamp <= at || lastFrameID.map({ frameId <= $0 }) == true { return previous }
        lastFrameID = frameId
        let measurement=measurementTimestamp ?? Double.nan
        let timebaseChanged=lastMeasurementBasis.map({$0 != measurementTimestampBasis}) ?? false
        if timebaseChanged { lastMeasurement=nil }
        lastMeasurementBasis=measurementTimestampBasis
        let validMeasurement=measurement.isFinite && lastMeasurement.map({measurement>$0}) != false
        let measurementGap=lastMeasurement.map({validMeasurement && measurement-$0>=Config.healthDeadline}) ?? false
        if validMeasurement { lastMeasurement=measurement }

        let motionObservable=aeSettleRemaining==0 && obstacleResult.qualityState=="OBSERVABLE" && obstacleResult.isValid
        let rotating=cached?.trackedObstacles.first.map { abs($0.pan-obstacleResult.pan)>0.15 && abs($0.distCM-obstacleResult.distCM)<10 } ?? false
        if timebaseChanged || !validMeasurement || measurementGap || !motionObservable || rotating || cached?.frameTimestamp.map({timestamp-$0>=Config.healthDeadline}) == true { tracks.removeAll() }
        let observations = obstacleResult.allObstacles.filter { isRealObstacle($0) }

        // Global greedy centroid/IoU assignment, independent of detection rank IDs.
        var edges: [(cost: Double, id: Int, index: Int)] = []
        for (id, track) in tracks {
            for (index, obstacle) in observations.enumerated() {
                let distance = hypot(Double(obstacle.x - track.obstacle.x), Double(obstacle.y - track.obstacle.y))
                let a = track.obstacle.bbox
                let b = obstacle.bbox
                let intersection = max(0, min(a.x+a.w,b.x+b.w)-max(a.x,b.x)) *
                    max(0, min(a.y+a.h,b.y+b.h)-max(a.y,b.y))
                let union = a.w*a.h + b.w*b.h - intersection
                let iou = union > 0 ? Double(intersection) / Double(union) : 0
                let radius = max(160, 0.45 * hypot(Double(a.w), Double(a.h)))
                let cost = distance / radius * 0.70 + (1-iou) * 0.30
                if cost <= 1.2 && (distance <= radius || iou >= 0.05) {
                    edges.append((cost,id,index))
                }
            }
        }
        edges.sort {
            if $0.cost != $1.cost { return $0.cost < $1.cost }
            if $0.id != $1.id { return $0.id < $1.id }
            return $0.index < $1.index
        }
        var assigned: [Int: Int] = [:]
        var used = Set<Int>()
        for edge in edges where assigned[edge.index] == nil && !used.contains(edge.id) {
            assigned[edge.index] = edge.id
            used.insert(edge.id)
        }
        var result = KinematicsResult(frameTimestamp: timestamp)
        for (index, detection) in observations.enumerated() {
            if !detection.distCM.isFinite || detection.distCM<=0 {
                guard HazardPolicy.type(detection.modeText) != "OBSTACLE" else { continue }
                var special=detection
                special.id = -(["DROP_OFF":1,"OVERHEAD":2,"SATURATION":3][HazardPolicy.type(detection.modeText)] ?? 4)
                result.trackedObstacles.append(special)
                result.obstacleTTCs[special.id] = .nan
                result.obstacleVzs[special.id] = .nan
                result.obstacleThreats[special.id]=HazardPolicy.classify(.nan,.nan,HazardPolicy.type(special.modeText))
                result.hazardEvidence[special.id]=HazardPolicy.evidence(special,timestamp,.nan,.nan,"UNKNOWN",nil,measurement,measurementTimestampBasis)
                continue
            }
            let id: Int
            if let matched = assigned[index] { id = matched } else { id = nextID; nextID += 1 }
            var obstacle = detection
            obstacle.id = id
            var track = tracks[id] ?? Track(obstacle: obstacle)
            track.obstacle = obstacle
            if track.missing>0 { track.times.removeAll();track.distances.removeAll();track.velocity=0 }
            track.missing = 0
            if validMeasurement {
                track.times.append(measurement)
                track.distances.append(obstacle.distCM)
            }
            if track.times.count > Config.motionHistoryLen {
                track.times.removeFirst()
                track.distances.removeFirst()
            }
            if motionObservable && !rotating && validMeasurement {
                track.motion=HazardPolicy.motion(track.times,track.distances,track.velocity)
                track.velocity=track.motion.filtered
            }
            var ttc = Float.infinity
            let displacement = (track.distances.first ?? obstacle.distCM) - obstacle.distCM
            let spread = (track.distances.max() ?? 0) - (track.distances.min() ?? 0)
            let shifted=track.times.map { $0-track.times[0] }
            let average=shifted.reduce(0,+)/Double(shifted.count)
            let reliableTime=shifted.count>=3 && shifted.reduce(0) { $0+($1-average)*($1-average) }>1e-9
            if validMeasurement && track.motion.status=="CLOSING" && reliableTime && displacement >= Config.minNetDisplacementCM && spread >= Config.motionDispThresholdCM &&
                track.velocity >= Config.vzMinApproachCmS && aeSettleRemaining == 0 {
                ttc = obstacle.distCM / track.velocity
            }
            result.obstacleTTCs[id] = ttc
            result.obstacleVzs[id] = track.velocity
            let observed=validMeasurement && reliableTime && track.times.count>=3 && motionObservable && !rotating
            let status=observed && ttc.isFinite ? "CLOSING":observed && track.motion.status=="NONCLOSING" ? "NONCLOSING":"UNKNOWN"

            result.obstacleThreats[id]=HazardPolicy.classify(obstacle.distCM,ttc,HazardPolicy.type(obstacle.modeText),status)
            result.hazardEvidence[id]=HazardPolicy.evidence(obstacle,timestamp,ttc,track.velocity,status,track.motion,measurement,measurementTimestampBasis)
            result.trackedObstacles.append(obstacle)
            tracks[id] = track
            used.insert(id)
        }
        for id in Array(tracks.keys) where !used.contains(id) {
            tracks[id]!.missing += 1
            if tracks[id]!.missing > 4 { tracks.removeValue(forKey: id) }
        }

        let rank = ["CRITICAL": 0, "WARNING": 1, "UNKNOWN": 2, "SAFE": 3]
        let primary = result.trackedObstacles.sorted {
            let a = rank[result.obstacleThreats[$0.id] ?? "UNKNOWN"]!
            let b = rank[result.obstacleThreats[$1.id] ?? "UNKNOWN"]!
            if a != b { return a < b }
            let at = result.obstacleTTCs[$0.id]!
            let bt = result.obstacleTTCs[$1.id]!
            if at != bt { return at < bt }
            if $0.distCM != $1.distCM { return $0.distCM < $1.distCM }
            return $0.id < $1.id
        }.first
        if let primary = primary {
            result.primaryTTC = result.obstacleTTCs[primary.id]!
            result.primaryVelocityZ = result.obstacleVzs[primary.id]!
            result.threatLevel = result.obstacleThreats[primary.id]!
            result.guidanceState = "HAZARD_DETECTED"
        }
        for name in ["LEFT", "CENTER", "RIGHT"] {
            let distance = obstacleResult.sectorDists[name] ?? .nan
            result.threats[name] = SectorThreat(name: name, distCM: distance, velocityZ: 0,
                ttc: .infinity, threatLevel: Self.threat(distance: distance, ttc: .infinity))
        }
        if ["LEFT", "CENTER", "RIGHT"].allSatisfy({
            (obstacleResult.sectorDists[$0] ?? .infinity) <= Config.distCriticalCM
        }) {
            result.safeDirection = "STOP"
            result.guidanceState = "HAZARD_BLOCKED (STOP)"
        }
        // Existing IMU collection and camera-only evasion policy stay intact.
        result.isEvading = false
        cached = result
        return result
    }

}
