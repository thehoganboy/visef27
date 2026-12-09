// HorusEyes 2.0 — AuditoryBudgetManager.swift
// ════════════════════════════════════════════════════════════════════════════════
// Strict Single-Stream Auditory Budgeting + CRITICAL Preemption + Uncertainty Hysteresis
// ════════════════════════════════════════════════════════════════════════════════

import Foundation

struct BudgetDecision {
    let isActive: Bool
    let pan: Float
    let proximity: Float
    let distCM: Float
    let ttc: Float
    let priorityScore: Float
    let volumeFactor: Float
    let safeDirection: String
    let cueMode: String          // "SHARP_PING", "ACOUSTIC_BLUR", "SYSTEM_FAULT_TONE", "MUTED"
    let threatLevel: String
    let suppressedCount: Int
    var hazardID: Int? = nil

    var renderRequest: WarningCueRequest? {
        guard isActive, volumeFactor.isFinite, volumeFactor > 0 else { return nil }
        let effective = pow(max(0, min(1, proximity)), Config.proximityPower)
        let critical = threatLevel == "CRITICAL"
        let mode: Int
        switch cueMode {
        case "SHARP_PING": mode = 0
        case "ACOUSTIC_BLUR": mode = 1
        case "SYSTEM_FAULT_TONE": mode = 2
        case "CAUTION_REMINDER": mode = 4
        default: return nil
        }
        let interval = effective >= 0.7
            ? 0.35 - (0.35 - Config.beepIntervalMin) * (effective - 0.7) / 0.3
            : Config.beepIntervalMax - (Config.beepIntervalMax - 0.35) * effective / 0.7
        let frequency = mode == 2 ? Config.faultToneFreqHi
            : mode == 4 ? 300 : Config.freqMin + (Config.freqMax - Config.freqMin) * effective
        return WarningCueRequest(mode: mode, hazardID: hazardID, critical: critical,
            duration: mode == 2 ? 0.12 : Double(Config.beepDuration), interval: mode == 2 ? 2.5 : Double(interval),
            gain: min(1, volumeFactor), frequency: frequency, pan: max(-1, min(1, pan)))
    }
}

final class AuditoryBudgetManager {
    // Single Stream Arbitration
    private var currentActiveId: Int? = nil
    private var activeHoldCounter: Int = 0
    private var pendingSwitchId: Int? = nil
    private var pendingSwitchCounter: Int = 0

    // Uncertainty Hysteresis Memory
    private var currentCueMode: String = "SHARP_PING"
    private var unresolvedReminderCount: Int = 0

    // Configuration Constants
    private let hysteresisBoost: Float = 1.15
    private let minHoldFrames: Int = 5
    private let switchConfirmFrames: Int = 3

    init() {}

    // Threat Score Calculation: 1/TTC + 1/Z^1.5 (NO penalty reduction on high uncertainty)
    static func computeThreatScore(
        ttc: Float,
        proximity: Float,
        distCM: Float,
        uncertainty: Float = 0.0
    ) -> Float {
        let kinetic: Float
        if ttc.isFinite && ttc > 0.0 {
            kinetic = 1.0 / max(ttc, Config.ttcEpsilon)
        } else {
            kinetic = 0.0
        }

        let safeDist = max(10.0, distCM)
        let staticRisk = pow(80.0 / safeDist, 1.5)
        let proxBias = 0.25 * proximity

        return kinetic + staticRisk + proxBias
    }

    func coordinate(
        obstacleResult: ObstacleDetectionResult,
        kinematicsResult: KinematicsResult,
        advisory: DirectionalAdvisory? = nil
    ) -> BudgetDecision {
        let distCM = obstacleResult.distCM
        let ttc = kinematicsResult.primaryTTC
        let threatLevel = kinematicsResult.threatLevel
        var safeDir = kinematicsResult.safeDirection
        _ = obstacleResult.uncertaintyScore
        let isEvading = kinematicsResult.isEvading

        // ── 0. Sensor Fault / 0-Lux Blind Override ────────────────────────────
        if !obstacleResult.isValid || obstacleResult.isZeroLuxBlind || threatLevel == "SENSOR_FAULT" || threatLevel == "UNKNOWN" || (advisory?.state == "UNKNOWN" && advisory?.reasonCode == "SENSOR_FAULT") {
            return BudgetDecision(
                isActive: true,
                pan: 0.0,
                proximity: 1.0,
                distCM: 0.0,
                ttc: .infinity,
                priorityScore: 99.0,
                volumeFactor: 1.0,
                safeDirection: "STOP",
                cueMode: "SYSTEM_FAULT_TONE",
                threatLevel: "SENSOR_FAULT",
                suppressedCount: 0
            )
        }

        if threatLevel == "PAUSED" || advisory?.reasonCode == "PAUSED" {
            return BudgetDecision(
                isActive: false,
                pan: 0.0,
                proximity: 0.0,
                distCM: distCM,
                ttc: .infinity,
                priorityScore: 0.0,
                volumeFactor: 0.0,
                safeDirection: "NONE",
                cueMode: "MUTED",
                threatLevel: "PAUSED",
                suppressedCount: 0
            )
        }

        // ── 0A. Authoritative Directional STOP Audio Synchronization (P0) ─────
        if let adv = advisory, adv.state == "STOP", adv.reasonCode == "DYNAMIC_COLLISION_RISK",
           let winner = kinematicsResult.candidates(in: obstacleResult).filter({
               kinematicsResult.ttc(for: $0, in: obstacleResult) <= Config.ttcCritical
           }).min(by: { kinematicsResult.ttc(for: $0, in: obstacleResult) < kinematicsResult.ttc(for: $1, in: obstacleResult) }) {
            let selectedTTC = kinematicsResult.ttc(for: winner, in: obstacleResult)
            currentActiveId = winner.id
            activeHoldCounter = 1
            pendingSwitchId = nil
            pendingSwitchCounter = 0
            return BudgetDecision(isActive: true, pan: winner.pan, proximity: 1, distCM: winner.distCM,
                ttc: selectedTTC, priorityScore: Self.computeThreatScore(ttc:selectedTTC,
                    proximity:winner.proximity,distCM:winner.distCM), volumeFactor:1, safeDirection:"STOP",
                cueMode:"SHARP_PING",threatLevel:"CRITICAL",
                suppressedCount:max(0,kinematicsResult.candidates(in: obstacleResult).count-1),hazardID:winner.id)
        }

        if let adv = advisory, adv.state == "STOP" {
            currentActiveId = 1
            activeHoldCounter = 1
            pendingSwitchId = nil
            pendingSwitchCounter = 0
            currentCueMode = "SHARP_PING"

            let isImmediateDanger = (threatLevel == "CRITICAL" ||
                                     adv.reasonCode == "CRITICAL_OBSTACLE" ||
                                     adv.reasonCode == "OVERHEAD_HAZARD" ||
                                     adv.reasonCode == "DROP_OFF_HAZARD")

            if isImmediateDanger {
                return BudgetDecision(
                    isActive: true,
                    pan: 0.0,
                    proximity: 1.0,
                    distCM: distCM.isFinite ? distCM : .nan,
                    ttc: ttc.isFinite ? ttc : .infinity,
                    priorityScore: 99.0,
                    volumeFactor: 1.0,
                    safeDirection: "STOP",
                    cueMode: "SHARP_PING",
                    threatLevel: "CRITICAL",
                    suppressedCount: max(0, obstacleResult.allObstacles.count - 1)
                )
            } else {
                // STOP caused by lack of supported continuation (e.g. CORRIDOR_OBSTRUCTED):
                // Halt without falsely claiming an imminent collision (finite TTC not fabricated)
                return BudgetDecision(
                    isActive: true,
                    pan: 0.0,
                    proximity: 0.70,
                    distCM: distCM.isFinite ? distCM : .nan,
                    ttc: .infinity,
                    priorityScore: 50.0,
                    volumeFactor: 0.85,
                    safeDirection: "STOP",
                    cueMode: "SHARP_PING",
                    threatLevel: "WARNING",
                    suppressedCount: max(0, obstacleResult.allObstacles.count - 1)
                )
            }
        }

        if let adv = advisory, adv.state == "UNAVAILABLE" {
            safeDir = "NONE"
            if threatLevel == "SAFE" {
                return BudgetDecision(
                    isActive: false,
                    pan: 0.0,
                    proximity: 0.0,
                    distCM: distCM,
                    ttc: .infinity,
                    priorityScore: 0.0,
                    volumeFactor: 0.0,
                    safeDirection: "NONE",
                    cueMode: "MUTED",
                    threatLevel: "SAFE",
                    suppressedCount: max(1, obstacleResult.allObstacles.count)
                )
            }
        }

        if kinematicsResult.hazardState == "COASTING_HAZARD" {
            return BudgetDecision(isActive: true, pan: 0, proximity: threatLevel == "CRITICAL" ? 1 : 0.7,
                distCM: .nan, ttc: .infinity, priorityScore: 99, volumeFactor: 1, safeDirection: "NONE",
                cueMode: "SHARP_PING", threatLevel: threatLevel, suppressedCount: 0)
        }

        // ── 0B. Directive 01B-A++ Task P1-F02: Monotonic Time-Based Bounded Reminder Policy (FPS-Independent) ──
        if kinematicsResult.hazardState == "LOST_UNRESOLVED" || threatLevel == "UNRESOLVED_HAZARD" {
            let lostTs = kinematicsResult.lostUnresolvedTimestamp
            let nowTs = kinematicsResult.timestamp
            let elapsedUnresolved = (lostTs > 0.0 && nowTs >= lostTs) ? (nowTs - lostTs) : 0.0

            if elapsedUnresolved <= 1.5 {
                return BudgetDecision(
                    isActive: true,
                    pan: 0.0,
                    proximity: 0.40,
                    distCM: distCM,
                    ttc: Float.infinity,
                    priorityScore: 15.0,
                    volumeFactor: 0.35,
                    safeDirection: "NONE",
                    cueMode: "CAUTION_REMINDER",
                    threatLevel: "UNRESOLVED_HAZARD",
                    suppressedCount: 0
                )
            } else {
                return BudgetDecision(
                    isActive: false,
                    pan: 0.0,
                    proximity: 0.0,
                    distCM: distCM,
                    ttc: Float.infinity,
                    priorityScore: 0.0,
                    volumeFactor: 0.0,
                    safeDirection: "NONE",
                    cueMode: "STANDBY_UNRESOLVED",
                    threatLevel: "UNRESOLVED_HAZARD",
                    suppressedCount: 0
                )
            }
        }

        // ── 1. Total Auditory Suppression Rule ────────────────────────────────
        // Complete silence if in safe region to prevent cognitive fatigue
        let isSuppressed = threatLevel == "SAFE" && (distCM >= Config.distSafeCM ||
                            obstacleResult.modeText.hasPrefix("SAFE") ||
                            (distCM >= Config.distAlertCM && ttc > Config.ttcWarning))

        if isSuppressed {
            currentActiveId = nil
            activeHoldCounter = 0
            pendingSwitchId = nil
            pendingSwitchCounter = 0
            currentCueMode = "MUTED"

            return BudgetDecision(
                isActive: false,
                pan: 0.0,
                proximity: 0.0,
                distCM: distCM,
                ttc: Float.infinity,
                priorityScore: 0.0,
                volumeFactor: 0.0,
                safeDirection: safeDir,
                cueMode: "MUTED",
                threatLevel: "SAFE",
                suppressedCount: max(1, obstacleResult.allObstacles.count)
            )
        }

        // ── 2. Single-Stream Allocation with CRITICAL Preemption ──────────────
        let candidates = kinematicsResult.candidates(in: obstacleResult)
        let allObstacles = candidates.isEmpty ? [
            SingleObstacle(
                id: 1, x: obstacleResult.x, y: obstacleResult.y,
                bbox: obstacleResult.bbox, pan: obstacleResult.pan,
                proximity: obstacleResult.proximity, distCM: obstacleResult.distCM,
                modeText: obstacleResult.modeText,
                uncertaintyScore: obstacleResult.uncertaintyScore,
                isWall: obstacleResult.isWall
            )
        ] : candidates

        var scored = [(score: Float, rawScore: Float, obs: SingleObstacle, ttc: Float)]()
        for obs in allObstacles {
            let obsTtc = kinematicsResult.ttc(for: obs, in: obstacleResult)
            let corridorWeight: Float = abs(obs.pan) <= 0.25 ? 1.5 : 1
            let rawScore = corridorWeight * AuditoryBudgetManager.computeThreatScore(
                ttc: obsTtc, proximity: obs.proximity, distCM: obs.distCM, uncertainty: obs.uncertaintyScore
            )
            let isCurrentActive = (currentActiveId != nil && currentActiveId == obs.id)
            let effectiveScore = isCurrentActive ? (rawScore * hysteresisBoost) : rawScore
            scored.append((effectiveScore, rawScore, obs, obsTtc))
        }

        func isCritical(_ item: (score: Float, rawScore: Float, obs: SingleObstacle, ttc: Float)) -> Bool {
            DistanceRisk.classify(item.obs.distCM) == .critical || item.ttc <= Config.ttcCritical
        }
        scored.sort {
            if isCritical($0) != isCritical($1) { return isCritical($0) }
            if $0.score == $1.score { return $0.obs.id < $1.obs.id }
            return $0.score > $1.score
        }
        let top = scored.first!

        // CRITICAL Preemption: If obstacle is critical (TTC <= 1.0s or Z <= 40cm), preempt immediately
        let isTopCritical = isCritical(top)
        let winnerObs: SingleObstacle
        let winnerTtc: Float
        let winnerScore: Float

        if isTopCritical && (currentActiveId != top.obs.id) {
            currentActiveId = top.obs.id
            activeHoldCounter = 1
            pendingSwitchId = nil
            pendingSwitchCounter = 0
            winnerObs = top.obs
            winnerTtc = top.ttc
            winnerScore = top.rawScore
        } else if currentActiveId == nil || currentActiveId == top.obs.id {
            currentActiveId = top.obs.id
            activeHoldCounter += 1
            pendingSwitchId = nil
            pendingSwitchCounter = 0
            winnerObs = top.obs
            winnerTtc = top.ttc
            winnerScore = top.rawScore
        } else {
            // New obstacle vying for audio stream
            if pendingSwitchId == top.obs.id {
                pendingSwitchCounter += 1
            } else {
                pendingSwitchId = top.obs.id
                pendingSwitchCounter = 1
            }

            if pendingSwitchCounter >= switchConfirmFrames || (activeHoldCounter >= minHoldFrames && pendingSwitchCounter >= 2) {
                currentActiveId = top.obs.id
                activeHoldCounter = 1
                pendingSwitchId = nil
                pendingSwitchCounter = 0
                winnerObs = top.obs
                winnerTtc = top.ttc
                winnerScore = top.rawScore
            } else {
                activeHoldCounter += 1
                let held = scored.first { $0.obs.id == currentActiveId } ?? top
                winnerObs = held.obs
                winnerTtc = held.ttc
                winnerScore = held.rawScore
            }
        }

        // ── 3. Direct Spatial Hazard Localization (FIX-M01 & TASK 01A-2) ──────
        let finalSafeDir: String
        if let adv = advisory {
            if adv.state == "UNAVAILABLE" {
                finalSafeDir = "NONE"
            } else if adv.state == "AVAILABLE" {
                finalSafeDir = adv.reasonCode == "AVAILABLE_FORWARD" ? "FORWARD" : ((adv.angleDeg ?? 0) > 0 ? "RIGHT" : "LEFT")
            } else {
                finalSafeDir = safeDir
            }
        } else {
            finalSafeDir = safeDir
        }

        let outputPan: Float
        if finalSafeDir == "STOP" {
            outputPan = 0.0
        } else {
            outputPan = max(Float(-1.0), min(Float(1.0), winnerObs.pan))
        }

        // ── 4. Full Warning Volume Preservation (Directive 01B Task A2) ──────
        // Do not attenuate warning volume solely based on camera rotation
        let volumeFactor: Float = 1.0

        // ── 5. Uncertainty Hysteresis [0.38, 0.48] ───────────────────────────
        let cueMode: String
        if winnerObs.uncertaintyScore >= Config.uncertaintyBlurOn {
            cueMode = "ACOUSTIC_BLUR"
        } else if winnerObs.uncertaintyScore <= Config.uncertaintyBlurOff {
            cueMode = "SHARP_PING"
        } else {
            cueMode = ["SHARP_PING", "ACOUSTIC_BLUR"].contains(currentCueMode) ? currentCueMode : "ACOUSTIC_BLUR"
        }
        currentCueMode = cueMode

        let suppressedCount = max(0, allObstacles.count - 1)

        return BudgetDecision(
            isActive: true,
            pan: outputPan,
            proximity: winnerTtc <= Config.ttcCritical && kinematicsResult.perObjectTTC != nil ? 1 : winnerObs.proximity,
            distCM: winnerObs.distCM,
            ttc: winnerTtc,
            priorityScore: winnerScore,
            volumeFactor: volumeFactor,
            safeDirection: finalSafeDir,
            cueMode: cueMode,
            threatLevel: (DistanceRisk.classify(winnerObs.distCM) == .critical || winnerTtc <= Config.ttcCritical) ? "CRITICAL" : threatLevel,
            suppressedCount: suppressedCount,
            hazardID: winnerObs.id
        )
    }
}
