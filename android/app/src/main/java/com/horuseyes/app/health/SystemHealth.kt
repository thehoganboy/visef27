package com.horuseyes.app.health

import com.horuseyes.app.Config
import com.horuseyes.app.budget.BudgetDecision
import com.horuseyes.app.kinematics.COASTING_DURATION_SEC

internal enum class Phase { INITIALIZING, OPERATIONAL, DEGRADED, FAULT, RECOVERING, PAUSED }
internal data class Ticket(val key: Long, val capturedAt: Double, val generation: Long)
internal data class HealthSnapshot(
    val phase: Phase, val reasons: List<String>, val decision: BudgetDecision,
    val frameKey: Long?, val muted: Boolean, val audioFailed: Boolean
)

/** All stage transitions share a short lock. No native operation holds it. */
class SystemHealth(
    private val audioEnabled: Boolean = true,
    internal val clock: () -> Double = { System.nanoTime() / 1e9 }
) {
    private var startedAt = clock()
    private var audioAt: Double? = null
    private var audioError = false
    private var cameraAt: Double? = null
    private var cameraKey: Long? = null
    private var cameraError = false
    private var cameraUnobservable = false
    private var claimedKey: Long? = null
    private var generation = 0L
    private var inflight: Ticket? = null
    private var proof: Ticket? = null
    private var latestDecision = BudgetDecision()
    private var criticalGeneration: Long? = null
    private var lastCritical: Pair<Double, BudgetDecision>? = null
    private var inferenceError: String? = null
    private var depthUnavailable: String? = null
    private var research = false
    private var researchAt: Double? = null
    private var audioRecoveredAt: Double? = null
    private var paused = false
    private var muted = false
    private var interrupted = false

    @Synchronized internal fun cameraFrame(key: Long, capturedAt: Double, visible: Boolean = true): Boolean {
        val now = clock()
        if (key <= 0 || !capturedAt.isFinite() || capturedAt > now ||
            now >= capturedAt + Config.HEALTH_DEADLINE_SEC ||
            cameraKey?.let { key <= it } == true || cameraAt?.let { capturedAt <= it } == true
        ) return false
        cameraKey = key
        cameraAt = capturedAt
        cameraError = false
        if (!visible && !cameraUnobservable) invalidate()
        cameraUnobservable = !visible
        return true
    }

    @Synchronized internal fun cameraFailure() {
        if (!cameraError) {
            cameraError = true
            invalidate()
        }
    }

    @Synchronized internal fun audioProgress() {
        val now = clock()
        if (audioError || audioAt?.let { now >= it + Config.HEALTH_DEADLINE_SEC } == true) {
            audioRecoveredAt = now
            interrupted = true
        }
        audioError = false
        audioAt = now
    }

    @Synchronized internal fun audioFailure() {
        audioError = true
        audioAt = null
    }

    @Synchronized internal fun inferenceFailed() {
        inferenceError = "INFERENCE_ERROR"
        invalidate()
    }

    @Synchronized internal fun configureDepth(researchMode: Boolean, unavailable: String? = null) {
        if (research == researchMode && depthUnavailable == unavailable) return
        research = researchMode
        researchAt = null
        depthUnavailable = unavailable
        inferenceError = null
        latestDecision = BudgetDecision()
        lastCritical = null
        startedAt = clock()
        claimedKey = cameraKey
        invalidate()
    }

    @Synchronized internal fun finishResearch(ticket: Ticket): Boolean {
        val valid = research && accepted(ticket, clock())
        if (inflight === ticket) inflight = null
        if (valid) {
            inferenceError = null
            researchAt = ticket.capturedAt
        }
        return valid
    }

    @Synchronized internal fun setPaused(value: Boolean) {
        if (paused != value) {
            paused = value
            startedAt = clock()
            claimedKey = cameraKey
            invalidate()
            lastCritical = null
        }
    }

    @Synchronized internal fun setMuted(value: Boolean) {
        muted = value
    }

    private fun invalidate() {
        generation++
        proof = null
        interrupted = true
    }

    @Synchronized internal fun begin(key: Long, capturedAt: Double): Ticket? {
        if (paused || cameraError || (cameraUnobservable && !research) ||
            (depthUnavailable != null && !research) || inflight != null || cameraKey != key || cameraAt != capturedAt ||
            claimedKey?.let { key <= it } == true || clock() >= capturedAt + Config.HEALTH_DEADLINE_SEC
        ) return null
        claimedKey = key
        return Ticket(key, capturedAt, generation).also { inflight = it }
    }

    @Synchronized internal fun canComplete(ticket: Ticket): Boolean = accepted(ticket, clock())

    @Synchronized internal fun discard(ticket: Ticket) {
        if (inflight === ticket) inflight = null
    }

    private fun accepted(ticket: Ticket, now: Double): Boolean =
        inflight === ticket && ticket.generation == generation && !paused && !cameraError &&
            now < ticket.capturedAt + Config.HEALTH_DEADLINE_SEC

    @Synchronized internal fun finish(ticket: Ticket, decision: BudgetDecision? = null, error: String? = null): Boolean {
        val valid = accepted(ticket, clock())
        if (inflight === ticket) inflight = null
        if (!valid) return false
        if (error != null) {
            inferenceError = error
            invalidate()
            return false
        }
        if (research || depthUnavailable != null) return false
        requireNotNull(decision)
        if (decision.sensorFault || decision.evidenceState == "FAULT") {
            inferenceError = "VISUAL_EVIDENCE"
            invalidate()
            return false
        }
        inferenceError = null
        proof = ticket
        latestDecision = decision
        if (decision.isActive && decision.threatLevel == "CRITICAL") {
            if (decision.evidenceState == "CURRENT") {
                lastCritical = ticket.capturedAt to decision
                criticalGeneration = ticket.generation
            }
        } else {
            lastCritical?.let { (at, hazard) ->
                val verifiedUpdate = ticket.generation == criticalGeneration && decision.evidenceState == "CURRENT" &&
                    decision.activeObstacleId == hazard.activeObstacleId &&
                    decision.threatLevel in listOf("WARNING", "SAFE")
                if (clock() >= at + COASTING_DURATION_SEC || verifiedUpdate) lastCritical = null
            }
        }
        return true
    }

    internal fun output(): BudgetDecision {
        val state = snapshot()
        return if (state.muted) state.decision.copy(isActive = false, cueMode = "MUTED", sensorFault = false)
            else state.decision
    }

    @Synchronized internal fun snapshot(): HealthSnapshot {
        val now = clock()
        val deadline = Config.HEALTH_DEADLINE_SEC
        val cameraWait = cameraAt == null
        val cameraFailed = cameraError || now >= (cameraAt ?: startedAt) + deadline
        val audioWait = audioEnabled && audioAt == null
        val audioFailed = audioEnabled && !research && (audioError || now >= (audioAt ?: startedAt) + deadline)
        val current = proof
        val fresh = current != null && now < current.capturedAt + deadline
        val working = inflight?.let { now < it.capturedAt + deadline } == true
        val overdue = inflight != null && !working
        val researchFresh = researchAt?.let { now < it + deadline } == true
        val inferenceFailed = overdue || (!fresh && !researchFresh && !working &&
            now >= (current?.capturedAt ?: researchAt ?: startedAt) + deadline)
        val retained = lastCritical?.let { (_, hazard) ->
            latestDecision.evidenceState != "CURRENT" ||
                latestDecision.activeObstacleId != hazard.activeObstacleId || latestDecision.threatLevel != "CRITICAL"
        } == true
        val expiredCoast = latestDecision.evidenceState == "STALE" &&
            lastCritical?.let { now < it.first + COASTING_DURATION_SEC } != true
        val evidenceError = inferenceError ?: depthUnavailable ?: when {
            research -> "RESEARCH_ONLY"
            cameraUnobservable -> "VISUAL_EVIDENCE"
            expiredCoast || retained -> "TRACK_LOST"
            else -> null
        }
        val reasons = buildList {
            if (cameraFailed) add("CAMERA")
            if (audioFailed) add("AUDIO")
            if (evidenceError != null) add(evidenceError)
            else if (inferenceFailed && !cameraFailed) add("INFERENCE_TIMEOUT")
            if (research && depthUnavailable == null && inferenceFailed && !cameraFailed &&
                "INFERENCE_TIMEOUT" !in this) add("INFERENCE_TIMEOUT")
        }
        val hardFault = cameraFailed || audioFailed || overdue || "INFERENCE_TIMEOUT" in reasons ||
            inferenceError == "INFERENCE_ERROR"

        val phase = when {
            paused -> Phase.PAUSED
            hardFault -> Phase.FAULT.also { interrupted = true }
            evidenceError != null -> Phase.DEGRADED.also { interrupted = true }
            fresh && !audioWait && !cameraWait && (
                audioRecoveredAt?.let { current!!.capturedAt > it } != false
            ) -> Phase.OPERATIONAL.also { interrupted = true }
            interrupted -> Phase.RECOVERING
            else -> Phase.INITIALIZING
        }

        if (hardFault && current != null && (cameraFailed || overdue)) proof = null

        val seen = lastCritical
        val stale = seen != null && now < seen.first + COASTING_DURATION_SEC
        val failed = phase == Phase.FAULT || phase == Phase.DEGRADED || phase == Phase.RECOVERING
        val live = phase == Phase.OPERATIONAL && (latestDecision.evidenceState != "STALE" || stale)
        val decision = when {
            live -> latestDecision
            failed && stale -> seen!!.second.copy(
                evidenceState = "STALE", hazardEvidence=seen.second.hazardEvidence.mapValues { if(it.key=="evidence_status") "STALE" else it.value }, evidenceAgeSeconds = now - seen.first, sensorFault = true,
                safeDirection = "NONE", guidanceState = "HAZARD_DETECTED",
                suppressedObstacles = emptyList(), suppressedCount = 0
            )
            failed -> BudgetDecision(sensorFault = true, evidenceState = "FAULT")
            else -> BudgetDecision()
        }
        return HealthSnapshot(phase, reasons, decision, if (live) current?.key else null, muted || research, audioFailed)
    }
}
