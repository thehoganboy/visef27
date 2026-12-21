import Foundation

struct BudgetDecision {
    var isActive = false
    var pan: Float = 0
    var proximity: Float = 0
    var distCM: Float = .nan
    var ttc: Float = .nan
    var priorityScore: Float = 0
    var volumeFactor: Float = 0
    var safeDirection = "NONE"
    var cueMode = "MUTED"
    var threatLevel = "UNKNOWN"
    var suppressedCount = 0
    var guidanceState = "PATH_UNVERIFIED"
    var activeObstacleID = 0
    var velocityZ: Float = .nan
    var evidenceState = "UNVERIFIED"
    var sensorFault = false
    var hazardEvidence: [String:Any] = [:]
    var evidenceAgeSeconds: Double = 0
    var suppressedObstacles: [SingleObstacle] = []
}

final class AuditoryBudgetManager {
    private let timeBased: Bool
    private var selectionTime: Double?
    private var activeSince: Double?
    private var pendingSince: Double?
    init(timeBased: Bool=Config.audioTimeHysteresisResearch) { self.timeBased=timeBased }
    private struct Candidate {
        let obstacle: SingleObstacle
        let distance: Float
        let ttc: Float
        let proximity: Float
        let threat: String
        let score: Double
    }
    private var activeID: Int?
    private var hold = 0
    private var pendingID: Int?
    private var pendingCount = 0
    private var cue = "MUTED"
    private var lastTimestamp: Double?
    private var lastDecision = BudgetDecision()
    private var lastHazard: BudgetDecision?
    private var lastSeen: Double?

    private func reset(_ id: Int? = nil) {
        activeSince=selectionTime;pendingSince=nil
        activeID = id
        hold = id == nil ? 0 : 1
        pendingID = nil
        pendingCount = 0
    }

    private func candidate(_ obstacle: SingleObstacle, _ kin: KinematicsResult) -> Candidate {
        let distance = obstacle.distCM.isFinite && obstacle.distCM > 0 ? obstacle.distCM : .nan
        let inputTTC = kin.obstacleTTCs[obstacle.id] ?? .nan
        let ttc: Float = inputTTC >= 0 ? inputTTC : .nan
        let proximity: Float = obstacle.proximity.isFinite ? max(0,min(1,obstacle.proximity)) : 0
        var threat = kin.obstacleThreats[obstacle.id] ?? HazardPolicy.classify(distance,ttc,HazardPolicy.type(obstacle.modeText))
        if threat=="SAFE" && kin.hazardEvidence[obstacle.id]?["physical_level"] as? String != "NO_HAZARD_OBSERVED" { threat="UNKNOWN" }
        let kinetic = ttc.isFinite ? 1 / max(Double(ttc),Double(Config.ttcEpsilon)) : 0
        let staticRisk = distance.isFinite ? pow(80 / max(10,Double(distance)),1.5) : 0
        return Candidate(obstacle: obstacle, distance: distance, ttc: ttc, proximity: proximity,
            threat: threat, score: kinetic + staticRisk + 0.25 * Double(proximity))
    }

    private func select(_ eligible: [Candidate]) -> Candidate {
        let critical = eligible.filter { $0.threat == "CRITICAL" }
        if let winner = critical.sorted(by: {
            $0.score == $1.score ? $0.obstacle.id < $1.obstacle.id : $0.score > $1.score
        }).first {
            reset(winner.obstacle.id)
            return winner
        }
        let top = eligible.sorted {
            let a = $0.score * ($0.obstacle.id == activeID ? 1.15 : 1)
            let b = $1.score * ($1.obstacle.id == activeID ? 1.15 : 1)
            return a == b ? $0.obstacle.id < $1.obstacle.id : a > b
        }[0]
        guard let current = eligible.first(where: { $0.obstacle.id == activeID }) else {
            reset(top.obstacle.id)
            return top
        }
        if top.obstacle.id == activeID {
            hold += 1
            pendingID = nil
            pendingCount = 0
            return current
        }
        if pendingID != top.obstacle.id { pendingID = top.obstacle.id; pendingCount = 0;pendingSince=selectionTime }
        pendingCount += 1
        let legacy=pendingCount>=3 || (hold>=5 && pendingCount>=2)
        let elapsed=selectionTime.flatMap { now in pendingSince.map { now-$0 } } ?? -1
        let held=selectionTime.flatMap { now in activeSince.map { now-$0 } } ?? -1
        let timed=elapsed+1e-9>=Config.audioConfirmSec || (held+1e-9>=Config.audioHoldSec && elapsed+1e-9>=Config.audioFastConfirmSec)
        if timeBased ? timed:legacy {
            reset(top.obstacle.id)
            return top
        }
        hold += 1
        return current
    }

    func coordinate(obstacleResult scene: ObstacleDetectionResult, kinematicsResult kin: KinematicsResult) -> BudgetDecision {
        let at = kin.frameTimestamp
        guard let at=at,at.isFinite,lastTimestamp.map({at > $0}) ?? true else {
            // Preserve all state, but never republish cached CURRENT as fresh proof.
            var rejected=lastDecision
            rejected.evidenceState=lastDecision.evidenceState=="STALE" ? "STALE":"FAULT"
            rejected.sensorFault=true
            if !rejected.hazardEvidence.isEmpty {rejected.hazardEvidence["evidence_status"]=rejected.evidenceState}
            return rejected
        }
        selectionTime=at
        let candidates = scene.allObstacles.filter(isRealObstacle).map { candidate($0, kin) }
        let eligible = candidates.filter { $0.threat == "CRITICAL" || $0.threat == "WARNING" }
        let fault = scene.isZeroLuxBlind || !scene.isValid || (!scene.distCM.isFinite && !HazardPolicy.nonmetric(scene)) ||
            scene.sectorDists.values.contains { !$0.isFinite } ||
            scene.modeText.hasPrefix("SENSOR_") || scene.modeText.hasPrefix("VISUAL_EVIDENCE_DEGRADED") ||
            scene.allObstacles.contains { $0.modeText.hasPrefix("SENSOR_") }
        let missing = lastHazard.map { stale in
            fault || !candidates.contains {
                $0.obstacle.id == stale.activeObstacleID && $0.threat != "UNKNOWN" && ($0.distance.isFinite || HazardPolicy.type($0.obstacle.modeText) != "OBSTACLE")
            }
        } ?? false
        var decision = BudgetDecision()
        if let stale = lastHazard, missing, let seen = lastSeen,
            at <= seen + Config.coastingDuration &&
            (eligible.isEmpty || (stale.threatLevel == "CRITICAL" && !eligible.contains { $0.threat == "CRITICAL" })) {
            decision = stale
            decision.evidenceState = "STALE"
            if !decision.hazardEvidence.isEmpty { decision.hazardEvidence["evidence_status"]="STALE" }
            decision.evidenceAgeSeconds = at - seen
            decision.sensorFault = fault
            decision.safeDirection = "NONE"
            decision.guidanceState = "HAZARD_DETECTED"
            decision.suppressedObstacles = candidates.map { $0.obstacle }
            decision.suppressedCount = candidates.count
            reset()
        } else if !eligible.isEmpty {
            let winner = select(eligible)
            let obstacle = winner.obstacle
            if !obstacle.uncertaintyScore.isFinite || obstacle.uncertaintyScore >= Config.uncertaintyBlurOn {
                cue = "ACOUSTIC_BLUR"
            } else if obstacle.uncertaintyScore <= Config.uncertaintyBlurOff || cue == "MUTED" {
                cue = "SHARP_PING"
            }
            decision.isActive = true
            decision.hazardEvidence=kin.hazardEvidence[obstacle.id] ?? HazardPolicy.evidence(obstacle,kin.frameTimestamp ?? 0,winner.ttc)
            decision.pan = obstacle.pan.isFinite ? max(-1,min(1,obstacle.pan)) : 0
            decision.proximity = winner.proximity
            decision.distCM = winner.distance
            decision.ttc = winner.ttc
            decision.priorityScore = Float(winner.score)
            decision.volumeFactor = 1
            decision.safeDirection = kin.safeDirection == "STOP" ? "STOP" : "NONE"
            decision.guidanceState = ["HAZARD_BLOCKED (STOP)","DROP_OFF_WARNING"].contains(kin.guidanceState) ?
                kin.guidanceState : "HAZARD_DETECTED"
            decision.cueMode = cue
            decision.threatLevel = winner.threat
            decision.activeObstacleID = obstacle.id
            decision.velocityZ = kin.obstacleVzs[obstacle.id] ?? .nan
            decision.evidenceState = "CURRENT"
            decision.sensorFault = fault
            decision.suppressedObstacles = candidates.filter { $0.obstacle.id != obstacle.id }.map { $0.obstacle }
            decision.suppressedCount = decision.suppressedObstacles.count
            if !fault { lastHazard = decision; lastSeen = at }
        } else {
            reset()
            cue = "MUTED"
            lastHazard = nil
            lastSeen = nil
            if !missing && !fault && !candidates.isEmpty && candidates.allSatisfy({ $0.threat == "SAFE" }) {
                decision.threatLevel = "SAFE"
            }
            decision.sensorFault = fault
            decision.evidenceState = fault ? "FAULT" : "UNVERIFIED"
            decision.suppressedCount = candidates.count
            decision.suppressedObstacles = candidates.map { $0.obstacle }
        }
        lastTimestamp = at
        lastDecision = decision
        return decision
    }
}
