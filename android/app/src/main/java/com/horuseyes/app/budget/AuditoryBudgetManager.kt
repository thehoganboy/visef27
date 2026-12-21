package com.horuseyes.app.budget

import com.horuseyes.app.Config
import com.horuseyes.app.kinematics.HazardPolicy
import com.horuseyes.app.kinematics.COASTING_DURATION_SEC
import com.horuseyes.app.kinematics.KinematicsResult
import com.horuseyes.app.kinematics.isRealObstacle
import com.horuseyes.app.vision.DepthResult
import com.horuseyes.app.vision.Obstacle
import kotlin.math.max
import kotlin.math.pow

data class BudgetDecision(
    val isActive: Boolean = false,
    val pan: Float = 0f,
    val proximity: Float = 0f,
    val distCm: Float = Float.NaN,
    val ttc: Float = Float.NaN,
    val velocityZ: Float = Float.NaN,
    val priorityScore: Float = 0f,
    val volumeFactor: Float = 0f,
    val safeDirection: String = "NONE",
    val guidanceState: String = "PATH_UNVERIFIED",
    val cueMode: String = "MUTED",
    val suppressedCount: Int = 0,
    val activeObstacleId: Int = 0,
    val threatLevel: String = "UNKNOWN",
    val suppressedObstacles: List<Obstacle> = emptyList(),
    val evidenceState: String = "UNVERIFIED",
    val sensorFault: Boolean = false,
    val evidenceAgeSeconds: Double = 0.0,
    val hazardEvidence: Map<String,Any?> = emptyMap()
)

/** Allocates one hazard stream by safety class, then by priority. */
class AuditoryBudgetManager(private val timeBased: Boolean = Config.AUDIO_TIME_HYSTERESIS_RESEARCH) {
    private var selectionTime: Double?=null
    private var activeSince: Double?=null
    private var pendingSince: Double?=null
    private data class Candidate(
        val obstacle: Obstacle,
        val distCm: Float,
        val ttc: Float,
        val proximity: Float,
        val threat: String,
        val score: Double
    )

    private var currentActiveId: Int? = null
    private var activeHoldCounter = 0
    private var pendingSwitchId: Int? = null
    private var pendingSwitchCounter = 0
    private var currentCueMode = "MUTED"
    private var lastTimestamp: Double? = null
    private var lastDecision = BudgetDecision()
    private var lastHazard: BudgetDecision? = null
    private var lastSeen: Double? = null

    private fun candidate(obstacle: Obstacle, kinematics: KinematicsResult): Candidate {
        val dist = obstacle.distCm.takeIf { it.isFinite() && it > 0f } ?: Float.NaN
        val ttc = kinematics.obstacleTtcs[obstacle.id]?.takeIf { it >= 0f } ?: Float.NaN
        val prox = obstacle.proximity.takeIf { it.isFinite() }?.coerceIn(0f, 1f) ?: 0f
        var threat = kinematics.obstacleThreats[obstacle.id] ?: HazardPolicy.classify(dist,ttc,HazardPolicy.type(obstacle.modeText))
        if(threat=="SAFE" && kinematics.hazardEvidence[obstacle.id]?.get("physical_level")!="NO_HAZARD_OBSERVED") threat="UNKNOWN"
        val kinetic = if (ttc.isFinite()) 1.0 / max(ttc.toDouble(), Config.TTC_EPSILON.toDouble()) else 0.0
        val static = if (dist.isFinite()) (80.0 / max(10.0, dist.toDouble())).pow(1.5) else 0.0
        return Candidate(obstacle, dist, ttc, prox, threat, kinetic + static + 0.25 * prox)
    }

    private fun resetSwitch(activeId: Int? = null) {
        activeSince=selectionTime;pendingSince=null
        currentActiveId = activeId
        activeHoldCounter = if (activeId == null) 0 else 1
        pendingSwitchId = null
        pendingSwitchCounter = 0
    }

    private fun select(eligible: List<Candidate>): Candidate {
        val critical = eligible.filter { it.threat == "CRITICAL" }
        if (critical.isNotEmpty()) {
            val winner = critical.maxWith(compareBy({ it.score }, { -it.obstacle.id }))
            resetSwitch(winner.obstacle.id)
            return winner
        }

        val top = eligible.maxWith(compareBy(
            { it.score * if (it.obstacle.id == currentActiveId) Config.HYSTERESIS_BOOST else 1f },
            { -it.obstacle.id }
        ))
        val current = eligible.find { it.obstacle.id == currentActiveId }
        if (current == null) {
            resetSwitch(top.obstacle.id)
            return top
        }
        if (top === current) {
            activeHoldCounter++
            pendingSwitchId = null
            pendingSwitchCounter = 0
            return current
        }

        if (pendingSwitchId != top.obstacle.id) {
            pendingSwitchId = top.obstacle.id
            pendingSwitchCounter = 0
            pendingSince=selectionTime
        }
        pendingSwitchCounter++
        val legacy=pendingSwitchCounter>=Config.SWITCH_CONFIRM_FRAMES || (activeHoldCounter>=Config.MIN_HOLD_FRAMES && pendingSwitchCounter>=2)
        val elapsed=selectionTime?.let { now -> pendingSince?.let { now-it } } ?: -1.0
        val held=selectionTime?.let { now -> activeSince?.let { now-it } } ?: -1.0
        val timed=elapsed+1e-9>=Config.AUDIO_CONFIRM_SEC || (held+1e-9>=Config.AUDIO_HOLD_SEC && elapsed+1e-9>=Config.AUDIO_FAST_CONFIRM_SEC)
        if (if(timeBased) timed else legacy) {
            resetSwitch(top.obstacle.id)
            return top
        }
        activeHoldCounter++
        return current
    }

    fun coordinate(depthRes: DepthResult, kinRes: KinematicsResult): BudgetDecision {
        val sensorFault = (!depthRes.distCm.isFinite() && !HazardPolicy.nonmetric(depthRes)) || depthRes.sectorDists.values.any { !it.isFinite() } ||
            depthRes.allObstacles.any {
                it.modeText.startsWith("SENSOR_") || it.modeText.startsWith("VISUAL_EVIDENCE_DEGRADED")
            }
        return coordinate(depthRes.allObstacles, kinRes, sensorFault)
    }

    fun coordinateFault(timestamp: Double?): BudgetDecision = coordinate(
        emptyList(), KinematicsResult(
            Float.NaN, Float.NaN, emptyMap(), "NONE", false, "UNKNOWN", emptyMap(), emptyMap(), emptyMap(),
            frameTimestamp = timestamp
        ), sensorFault = true
    )

    private fun coordinate(obstacles: List<Obstacle>, kinRes: KinematicsResult, sensorFault: Boolean): BudgetDecision {
        val timestamp = kinRes.frameTimestamp
        val previous = lastTimestamp
        if (timestamp == null || !timestamp.isFinite() || (previous != null && timestamp <= previous)) {
            // No state mutation, and no cached CURRENT proof for the health gate.
            val state=if(lastDecision.evidenceState=="STALE") "STALE" else "FAULT"
            return lastDecision.copy(evidenceState=state,sensorFault=true,
                hazardEvidence=lastDecision.hazardEvidence.mapValues { if(it.key=="evidence_status") state else it.value })
        }

        selectionTime=timestamp
        val candidates = obstacles.filter(::isRealObstacle).map { candidate(it, kinRes) }
        val eligible = candidates.filter { it.threat == "WARNING" || it.threat == "CRITICAL" }

        val stale = lastHazard
        val seen = lastSeen
        val missing = stale != null && (sensorFault || candidates.none {
            it.obstacle.id == stale.activeObstacleId && it.threat != "UNKNOWN" && (it.distCm.isFinite() || HazardPolicy.type(it.obstacle.modeText)!="OBSTACLE")
        })
        val decision = if (stale != null && missing && timestamp != null && seen != null &&
            timestamp <= seen + COASTING_DURATION_SEC &&
            (eligible.isEmpty() || (stale.threatLevel == "CRITICAL" && eligible.none { it.threat == "CRITICAL" }))
        ) {
            resetSwitch()
            stale.copy(
                evidenceState = "STALE", hazardEvidence=stale.hazardEvidence.mapValues { if(it.key=="evidence_status") "STALE" else it.value }, evidenceAgeSeconds = timestamp - seen, sensorFault = sensorFault,
                safeDirection = "NONE", guidanceState = "HAZARD_DETECTED",
                suppressedObstacles = candidates.map { it.obstacle }, suppressedCount = candidates.size
            )
        } else if (eligible.isNotEmpty()) {
            val winner = select(eligible)
            val obstacle = winner.obstacle
            val uncertainty = obstacle.uncertaintyScore
            val cueMode = when {
                !uncertainty.isFinite() || uncertainty >= Config.UNCERTAINTY_BLUR_THRESHOLD -> "ACOUSTIC_BLUR"
                uncertainty <= Config.UNCERTAINTY_SHARP_THRESHOLD || currentCueMode == "MUTED" -> "SHARP_PING"
                else -> currentCueMode
            }
            currentCueMode = cueMode
            val guidance = when (kinRes.guidanceState) {
                "HAZARD_BLOCKED (STOP)", "DROP_OFF_WARNING" -> kinRes.guidanceState
                else -> "HAZARD_DETECTED"
            }
            val suppressed = candidates.filter { it.obstacle.id != obstacle.id }.map { it.obstacle }
            BudgetDecision(
                isActive = true, pan = obstacle.pan.takeIf { it.isFinite() }?.coerceIn(-1f, 1f) ?: 0f,
                proximity = winner.proximity, distCm = winner.distCm, ttc = winner.ttc,
                priorityScore = winner.score.toFloat(), volumeFactor = 1f,
                safeDirection = if (kinRes.safeDirection == "STOP") "STOP" else "NONE",
                guidanceState = guidance, cueMode = cueMode, suppressedCount = suppressed.size,
                threatLevel = winner.threat, activeObstacleId = obstacle.id,
                velocityZ = kinRes.obstacleVzs[obstacle.id]?.takeIf { it.isFinite() } ?: Float.NaN,
                suppressedObstacles = suppressed, evidenceState = "CURRENT", sensorFault = sensorFault,
                hazardEvidence=kinRes.hazardEvidence[obstacle.id] ?: HazardPolicy.evidence(obstacle,timestamp ?: 0.0,winner.ttc)
            ).also {
                // Keep the exact audible winner and its last confirmed timestamp.
                if (!sensorFault) {
                    lastHazard = it
                    lastSeen = timestamp
                }
            }
        } else {
            resetSwitch()
            currentCueMode = "MUTED"
            lastHazard = null
            lastSeen = null
            val observedSafe = !missing && !sensorFault && candidates.isNotEmpty() && candidates.all { it.threat == "SAFE" }
            BudgetDecision(
                threatLevel = if (observedSafe) "SAFE" else "UNKNOWN",
                evidenceState = if (sensorFault) "FAULT" else "UNVERIFIED",
                sensorFault = sensorFault, suppressedCount = candidates.size,
                suppressedObstacles = candidates.map { it.obstacle }
            )
        }
        lastTimestamp = timestamp
        lastDecision = decision
        return decision
    }
}
