package com.horuseyes.app.health

import com.horuseyes.app.budget.BudgetDecision
import com.horuseyes.app.vision.CalibrationTrust
import com.horuseyes.app.vision.DepthModelState
import com.horuseyes.app.vision.InferenceAvailability
import com.horuseyes.app.vision.ModelIntegrity
import org.junit.Assert.*
import org.junit.Test

class ResearchDepthTest {
    @Test fun researchKeepsInferenceWatchdog() {
        var now = 0.0
        val health = SystemHealth(audioEnabled = false, clock = { now })
        health.configureDepth(true)
        health.cameraFrame(1, now)
        assertTrue(health.finishResearch(checkNotNull(health.begin(1, now))))
        now = .51
        health.cameraFrame(2, now)
        assertEquals(Phase.FAULT, health.snapshot().phase)
        assertTrue("INFERENCE_TIMEOUT" in health.snapshot().reasons)
        assertFalse(health.output().isActive)
    }
    @Test fun orthogonalModelProperties() {
        for (integrity in ModelIntegrity.values()) for (availability in InferenceAvailability.values())
            for (trust in CalibrationTrust.values()) {
                val state = DepthModelState(integrity, availability, trust)
                val runnable = integrity == ModelIntegrity.VALID && availability == InferenceAvailability.AVAILABLE
                assertEquals(runnable, state.canRun(true))
                assertEquals(runnable && trust == CalibrationTrust.VERIFIED, state.canRun(false))
                assertFalse(state.canProvideMetricEvidence(true))
            }
    }

    @Test fun researchAndConfigurationNeverPublishSafetyEvidence() {
        var now = 0.0
        val health = SystemHealth(audioEnabled = false, clock = { now })
        val verified = BudgetDecision(isActive = true, threatLevel = "CRITICAL", evidenceState = "CURRENT")
        fun ticket(key: Long): Ticket {
            now += .01
            assertTrue(health.cameraFrame(key, now))
            return checkNotNull(health.begin(key, now))
        }
        assertTrue(health.finish(ticket(1), verified))
        assertEquals(Phase.OPERATIONAL, health.snapshot().phase)
        val staleProduction = ticket(2)
        health.configureDepth(true)
        assertFalse(health.finish(staleProduction, verified))
        assertFalse(health.finish(ticket(3), verified))
        assertTrue(health.finishResearch(ticket(4)))
        val research = health.snapshot()
        assertEquals(Phase.DEGRADED, research.phase)
        assertTrue(research.muted)
        assertFalse(research.decision.isActive)
        assertNull(research.frameKey)
        val staleResearch = ticket(5)
        health.configureDepth(false, "CALIBRATION_UNVERIFIED")
        assertFalse(health.finishResearch(staleResearch))
        now += 1.0
        assertTrue(health.cameraFrame(6, now))
        assertNull(health.begin(6, now))
        val production = health.snapshot()
        assertEquals(Phase.DEGRADED, production.phase)
        assertEquals(listOf("CALIBRATION_UNVERIFIED"), production.reasons)
        assertFalse(production.decision.isActive)
        health.configureDepth(false)
        assertTrue(health.finish(ticket(7), verified))
    }
}
