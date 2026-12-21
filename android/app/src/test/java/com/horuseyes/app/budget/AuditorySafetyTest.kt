package com.horuseyes.app.budget

import android.graphics.Rect
import com.google.gson.JsonArray
import com.google.gson.JsonParser
import com.horuseyes.app.audio.PcmScheduler
import com.horuseyes.app.audio.PcmSink
import com.horuseyes.app.kinematics.KinematicsEngine
import com.horuseyes.app.kinematics.KinematicsResult
import com.horuseyes.app.vision.DepthResult
import com.horuseyes.app.vision.Obstacle
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.random.Random

class AuditorySafetyTest {
    private fun obstacle(
        id: Int, dist: Float, pan: Float = 0f, prox: Float = 0f, uncertainty: Float = 0.1f, mode: String = "OBJECT"
    ): Obstacle {
        val x = 80 + id * 200
        return Obstacle(id, x, 100, Rect(x - 25, 75, x + 25, 125), pan, dist, prox, uncertainty, modeText = mode)
    }

    private fun detection(obstacles: List<Obstacle>, sceneRange: Float = 250f) = DepthResult(
        rawDisparity = floatArrayOf(1f), width = 640, height = 480, distCm = sceneRange,
        pan = obstacles.firstOrNull()?.pan ?: 0f, proximity = obstacles.firstOrNull()?.proximity ?: 0f,
        uncertaintyScore = 0.1f, isSaturated = false,
        sectorDists = mapOf("LEFT" to 250f, "CENTER" to 250f, "RIGHT" to 250f), allObstacles = obstacles
    )

    private fun kinematics(ttcs: Map<Int, Float>, at: Double, threat: String = "WARNING") = KinematicsResult(
        Float.POSITIVE_INFINITY, 0f, emptyMap(), "RIGHT", true, threat, ttcs,
        ttcs.mapValues { if (it.value == Float.POSITIVE_INFINITY) 0f else 123f }, emptyMap(), frameTimestamp = at
    )

    private fun JsonArray.number(index: Int): Float = get(index).asString.toFloat()

    @Test fun sharedGoldenFixtures() {
        val root = javaClass.getResourceAsStream("/golden_test_cases.json")!!.bufferedReader().use {
            JsonParser.parseReader(it).asJsonObject
        }
        val cases = root.getAsJsonArray("he001_cases")
        var frameCount = 0
        for (testCase in cases.map { it.asJsonObject }) {
            val budget = AuditoryBudgetManager()
            var snapshot = BudgetDecision()
            var previousTimestamp: Double? = null
            for (frame in testCase.getAsJsonArray("frames").map { it.asJsonObject }) {
                val at = frame.get("at").asDouble
                val pairs = frame.getAsJsonArray("candidates").map { it.asJsonArray }.map { row ->
                    obstacle(row[0].asInt, row.number(1), row.number(3), row.number(4), row.number(5),
                        if (row.size() > 6) row[6].asString else "OBJECT") to
                        if (row[2].isJsonNull) Float.POSITIVE_INFINITY else row.number(2)
                }
                val scene = detection(pairs.map { it.first }, frame.get("scene_range")?.asString?.toFloat() ?: 250f)
                val result = kinematics(pairs.associate { it.first.id to it.second }, at,
                    frame.get("global_threat")?.asString ?: "WARNING")
                val decision = budget.coordinate(scene, result)
                val expected = frame.getAsJsonArray("expect")
                val winnerId = expected[0].asInt
                val evidence = expected[2].asString
                val label = testCase.get("id").asString + " at " + at
                assertEquals(label, winnerId, decision.activeObstacleId)
                assertEquals(label, expected[1].asString, decision.threatLevel)
                assertEquals(label, evidence, decision.evidenceState)
                assertEquals(label, winnerId != 0, decision.isActive)
                assertEquals(label, if (winnerId == 0) 0f else 1f, decision.volumeFactor, 0f)
                assertEquals(label, "NONE", decision.safeDirection)
                when {
                    evidence == "CURRENT" && at != previousTimestamp -> {
                        val (obstacle, ttc) = pairs.first { it.first.id == winnerId }
                        assertEquals(label, obstacle.pan.takeIf { it.isFinite() } ?: 0f, decision.pan, 0f)
                        assertEquals(label, obstacle.proximity.takeIf { it.isFinite() } ?: 0f, decision.proximity, 0f)
                        assertEquals(label, obstacle.distCm, decision.distCm, 0f)
                        assertEquals(label, ttc, decision.ttc, 0f)
                        assertFalse(label, decision.suppressedObstacles.any { it.id == winnerId })
                        snapshot = decision
                    }
                    evidence == "STALE" -> {
                        assertEquals(label, snapshot.pan, decision.pan, 0f)
                        assertEquals(label, snapshot.proximity, decision.proximity, 0f)
                        assertEquals(label, snapshot.distCm, decision.distCm, 0f)
                        assertEquals(label, snapshot.ttc, decision.ttc, 0f)
                        assertEquals(label, snapshot.cueMode, decision.cueMode)
                        assertTrue(label, decision.evidenceAgeSeconds > 0.0)
                    }
                    winnerId == 0 -> {
                        assertEquals(label, "PATH_UNVERIFIED", decision.guidanceState)
                        assertTrue(label, decision.ttc.isNaN())
                        assertEquals(label, evidence == "FAULT", decision.sensorFault)
                    }
                }
                previousTimestamp = at
                frameCount++
            }
        }
        println("[HE-001 Kotlin] Shared decision fixtures: ${cases.size()} sequences, $frameCount frames PASS")
    }

    @Test fun randomizedOrderTiesAndThresholds() {
        val random = Random(1001)
        repeat(512) {
            val distance = listOf(39.999f, 40f, 40.001f, 260f).random(random)
            val ttc = listOf(0.8f, 1f, 1.001f, Float.POSITIVE_INFINITY).random(random)
            val warning = obstacle(2, 41f, -0.6f, 0.98f)
            val other = obstacle(3, distance, 0.6f, uncertainty = random.nextFloat())
            val budget = AuditoryBudgetManager()
            budget.coordinate(detection(listOf(warning)), kinematics(mapOf(2 to 1.01f), 0.0))
            val decision = budget.coordinate(detection(listOf(warning, other).shuffled(random)),
                kinematics(mapOf(2 to 1.01f, 3 to ttc), 0.1))
            val critical = distance <= 40f || ttc <= 1f
            assertEquals(if (critical) 3 else 2, decision.activeObstacleId)
            assertEquals(if (critical) "CRITICAL" else "WARNING", decision.threatLevel)

            val tied = listOf(obstacle(3, 40f, -0.5f, uncertainty = 0.99f), obstacle(8, 40f, 0.5f, uncertainty = 0.01f))
            assertEquals(3, budget.coordinate(detection(tied.shuffled(random)),
                kinematics(mapOf(3 to Float.POSITIVE_INFINITY, 8 to Float.POSITIVE_INFINITY), 0.2)).activeObstacleId)
        }
        println("[HE-001 Kotlin] Seeded ordering, thresholds, uncertainty, ties: 512 trials PASS")
    }

    private class RecordingSink : PcmSink {
        var acceptSamples = PcmScheduler.BLOCK_FRAMES * 2
        var discards = 0
        var lastWrite = ShortArray(0)
        var queued = 0

        override fun write(pcm: ShortArray, offset: Int, samples: Int): Int {
            assertTrue(samples in 1..PcmScheduler.BLOCK_FRAMES * 2)
            val accepted = minOf(acceptSamples, samples)
            lastWrite = pcm.copyOfRange(offset, offset + accepted)
            queued += accepted
            return accepted
        }

        override fun discardQueuedPcm() {
            discards++
            queued = 0
        }

        fun peak(channel: Int): Int = lastWrite.indices.filter { it % 2 == channel }
            .maxOfOrNull { abs(lastWrite[it].toInt()) } ?: 0
    }

    @Test fun detectionThroughPcmWithBackpressure() {
        val sink = RecordingSink()
        val pcm = PcmScheduler(sink, java.util.Random(1001))
        val kin = KinematicsEngine()
        val budget = AuditoryBudgetManager()
        fun process(at: Double, vararg obstacles: Obstacle): BudgetDecision {
            val frame = detection(obstacles.toList())
            return budget.coordinate(frame, kin.compute(frame, at,measurementTimestamp=at)).also { pcm.decision = it }
        }

        val start = 1_000_000_000.0
        val warning = obstacle(1, 65f, -1f, 0.05f)
        assertEquals("WARNING", process(start, warning).threatLevel)
        pcm.writeNextBlock()
        assertTrue(sink.peak(0) > 100)
        repeat(9) { pcm.writeNextBlock() }
        assertTrue(sink.lastWrite.all { it == 0.toShort() })
        sink.acceptSamples = 40
        assertEquals(40, pcm.writeNextBlock())
        sink.acceptSamples = 0
        assertEquals(0, pcm.writeNextBlock())
        val queuedSilence = sink.queued
        val before = sink.discards

        val critical = obstacle(2, 35f, 1f)
        val preempts = process(start + 0.1, warning, critical)
        assertEquals(critical.id, preempts.activeObstacleId)
        assertEquals(1f, preempts.pan, 0f)
        assertEquals(0f, preempts.proximity, 0f)
        assertEquals(Float.POSITIVE_INFINITY, preempts.ttc, 0f)
        for(rejected in listOf(process(start + 0.1),process(start + 0.05))) {
            assertEquals(preempts.activeObstacleId,rejected.activeObstacleId)
            assertEquals(preempts.threatLevel,rejected.threatLevel)
            assertEquals(preempts.pan,rejected.pan,0f)
            assertTrue(rejected.sensorFault);assertEquals("FAULT",rejected.evidenceState)
        }
        sink.acceptSamples = PcmScheduler.BLOCK_FRAMES * 2
        pcm.writeNextBlock()
        assertEquals(before + 1, sink.discards)
        assertTrue(sink.queued < queuedSilence)
        assertTrue(sink.peak(1) > 100 && sink.peak(1) > sink.peak(0) * 4)

        for (at in listOf(0.3, 0.6)) {
            val coast = if (at == 0.6) {
                budget.coordinateFault(start + at).also { pcm.decision = it }
            } else process(start + at)
            assertEquals("STALE", coast.evidenceState)
            assertEquals(at == 0.6, coast.sensorFault)
            assertEquals(35f, coast.distCm, 0f)
            assertEquals(1f, coast.pan, 0f)
            assertEquals("CRITICAL", coast.threatLevel)
            val heard = List(35) {
                pcm.writeNextBlock()
                sink.peak(1) > 100 && sink.peak(1) > sink.peak(0) * 4
            }
            assertTrue(heard.any { it })
        }
        val expired = process(start + 0.71)
        assertEquals("UNKNOWN", expired.threatLevel)
        pcm.writeNextBlock()
        assertTrue(sink.lastWrite.all { it == 0.toShort() })

        val faultyFrame = detection(emptyList(), Float.NaN)
        pcm.decision = budget.coordinate(faultyFrame, kin.compute(faultyFrame, start + 0.72))
        assertTrue(pcm.decision.sensorFault)
        pcm.writeNextBlock()
        assertTrue(sink.peak(0) == sink.peak(1) && sink.peak(1) > 100)

        val seen = process(start + 1.0, critical)
        assertEquals("CRITICAL", seen.threatLevel)
        pcm.writeNextBlock()
        assertTrue(sink.peak(1) > 100)
        val stale = process(start + 1.2)
        assertEquals("STALE", stale.evidenceState)
        val replacement = process(start + 1.3, obstacle(0, 39f, -1f, 0.30f))
        pcm.writeNextBlock()
        assertEquals("CURRENT", replacement.evidenceState)
        assertTrue(replacement.activeObstacleId != stale.activeObstacleId)
        assertTrue(sink.peak(0) > 100 && sink.peak(0) > sink.peak(1) * 4)
        println("[HE-001 Kotlin] Detection → production PCM writer: bounded writes, partial-write preemption, coast, expiry, fault, stale-hazard replacement PASS")
    }

    @Test fun decisionToPcmLatencyAtPacedHostSink() {
        val trials = 60
        val rng = Random(1001)
        val latencies = DoubleArray(trials)
        data class Sample(val started: Long, val latch: CountDownLatch, val index: Int)
        val pending = java.util.concurrent.atomic.AtomicReference<Sample>()
        val sink = object : PcmSink {
            override fun write(pcm: ShortArray, offset: Int, samples: Int): Int {
                val marker = pending.get()
                val indices = offset until offset + samples step 2
                val left = if (marker != null) indices.maxOf { abs(pcm[it].toInt()) } else 0
                val right = if (marker != null) indices.maxOf { abs(pcm[it + 1].toInt()) } else 0
                if (marker != null && right > maxOf(100, 2 * left) &&
                    pending.compareAndSet(marker, null)
                ) {
                    latencies[marker.index] = (System.nanoTime() - marker.started) / 1e6
                    marker.latch.countDown()
                }
                return samples
            }
            override fun discardQueuedPcm() = Unit
        }
        val pcm = PcmScheduler(sink)
        val clock = Executors.newSingleThreadScheduledExecutor()
        val warning = BudgetDecision(isActive = true, activeObstacleId = 1, threatLevel = "WARNING",
            cueMode = "SHARP_PING", pan = -1f, proximity = 0f, volumeFactor = 1f)
        val critical = BudgetDecision(isActive = true, activeObstacleId = 2, threatLevel = "CRITICAL",
            cueMode = "SHARP_PING", pan = 1f, proximity = 0f, volumeFactor = 1f, ttc = 0.8f)
        try {
            clock.scheduleAtFixedRate({ pcm.writeNextBlock() }, 0, 10, TimeUnit.MILLISECONDS)
            repeat(trials) { index ->
                pcm.decision = warning
                Thread.sleep(rng.nextLong(90, 140))
                val marker = Sample(System.nanoTime(), CountDownLatch(1), index)
                pending.set(marker)
                pcm.decision = critical
                assertTrue("No critical PCM for trial $index", marker.latch.await(2, TimeUnit.SECONDS))
            }
        } finally {
            clock.shutdownNow()
        }
        latencies.sort()
        fun percentile(p: Double) = latencies[ceil(p * trials).toInt() - 1]
        println("[HE-001 Kotlin/JVM] $trials trials, 44.1 kHz stereo, 10 ms paced sink, decision-to-PCM " +
            "P50=%.3f ms P95=%.3f ms P99=%.3f ms".format(java.util.Locale.US, percentile(0.50), percentile(0.95), percentile(0.99)))
    }

    @Test fun he008R1TimestampIntegrity() {
        val doc=javaClass.getResourceAsStream("/he008_scheduling_cases.json")!!.bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
        for(c in doc.getAsJsonArray("timestamp_integrity")) for(timed in listOf(false,true)) {
            val budget=AuditoryBudgetManager(timed)
            for(row in c.asJsonObject.getAsJsonArray("frames")) {
                val f=row.asJsonObject;val kind=f["kind"].asString
                val at=if(f["at"].isJsonNull) null else f["at"].asDouble
                val a=obstacle(1,if(kind=="critical") 35f else if(kind=="challenger") 45f else 75f,prox=.8f)
                val b=obstacle(2,65f,prox=.8f)
                val kin=kinematics(mapOf(1 to if(kind=="challenger") 1.01f else Float.POSITIVE_INFINITY,2 to Float.POSITIVE_INFINITY),0.0).copy(frameTimestamp=at)
                val d=budget.coordinate(detection(if(kind=="missing") emptyList() else listOf(a,b)),kin)
                val proof=(d.hazardEvidence["frame_timestamp_s"] as? Number)?.toDouble()
                println("[HE008_R1_TIMESTAMP] ${c.asJsonObject["id"]} timed=$timed input=$f id=${d.activeObstacleId} evidence=${d.evidenceState} proof=$proof")
                assertEquals(f[if(timed) "expected_time" else "expected_legacy"].asInt,d.activeObstacleId)
                assertEquals(f["evidence"].asString,d.evidenceState)
                assertEquals(f["rejected"].asBoolean,d.sensorFault)
                if(d.sensorFault) assertFalse(com.horuseyes.app.audio.WarningCadence.eligible(d))
                assertEquals(if(f["proof_at"].isJsonNull) null else f["proof_at"].asDouble,proof)
            }
        }
    }

    @Test fun he008R1ProductionSelectionMatchesA0() {
        val old=LegacyHE008Budget();val modern=AuditoryBudgetManager()
        assertFalse(com.horuseyes.app.Config.AUDIO_TIME_HYSTERESIS_RESEARCH)
        assertFalse(com.horuseyes.app.Config.AUDIO_ADAPTIVE_RESEARCH)
        repeat(512) { i ->
            val a=obstacle(1,if(i%31==0) 35f else if(i%7<3) 45f else 75f,pan=-.5f,prox=.8f)
            val b=obstacle(2,65f,pan=.5f,prox=.8f)
            val scene=detection(listOf(a,b));val kin=kinematics(mapOf(1 to Float.POSITIVE_INFINITY,2 to Float.POSITIVE_INFINITY),10+i/30.0)
            assertEquals(old.coordinate(scene,kin),modern.coordinate(scene,kin))
        }
    }

    @Test fun he008SharedSchedulingAndOccupancy() {
        val doc=javaClass.getResourceAsStream("/he008_scheduling_cases.json")!!.bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
        for(case in doc.getAsJsonArray("hysteresis")) {
            val budget=AuditoryBudgetManager(true)
            for(frame in case.asJsonObject.getAsJsonArray("frames")) {
                val f=frame.asJsonObject;val challenger=f["challenger"].asBoolean
                val a=obstacle(1,if(challenger) 45f else 75f,prox=.8f);val b=obstacle(2,65f,prox=.8f)
                val result=budget.coordinate(detection(listOf(a,b)),kinematics(mapOf(1 to if(challenger) 1.01f else Float.POSITIVE_INFINITY,2 to Float.POSITIVE_INFINITY),f["at"].asDouble))
                assertEquals(case.asJsonObject["id"].asString,f["expected"].asInt,result.activeObstacleId)
                assertEquals("WARNING",result.threatLevel)
            }
        }
        for(case in doc.getAsJsonArray("freshness")) {
            val c=case.asJsonObject;val at=if(c["at"].isJsonNull) null else c["at"].asDouble
            assertEquals(c["expected"].asBoolean,com.horuseyes.app.audio.WarningCadence.fresh(at,c["now"].asDouble))
        }
        for(case in doc.getAsJsonArray("cadence")) {
            val policy=com.horuseyes.app.audio.WarningCadence(1000,case.asJsonObject["enabled"].asBoolean)
            for(step in case.asJsonObject.getAsJsonArray("steps")) {
                val f=step.asJsonObject
                repeat(f["frames"].asInt) { policy.observe(1.0,1.0,f["category"].asInt) }
                val z=if(f["z"].isJsonNull) Float.NaN else f["z"].asFloat
                val t=if(f["ttc"].asString=="INF") Float.POSITIVE_INFINITY else f["ttc"].asFloat
                assertEquals(f["expected"].asDouble,policy.interval(f["base"].asDouble,f["id"].asInt,f["eligible"].asBoolean,f["critical"].asBoolean,f["fault"].asBoolean,z,t),1e-9)
            }
        }
    }

    @Test fun he008ProductionPcmAdaptiveAndCriticalOverride() {
        val sink=object: PcmSink {
            var peak=0
            override fun write(pcm: ShortArray,offset: Int,samples: Int): Int {
                peak=pcm.drop(offset).take(samples).maxOf { abs(it.toInt()) };return samples
            }
            override fun discardQueuedPcm() {}
        }
        var now=0.0
        val a=PcmScheduler(sink,java.util.Random(8008),false,clock={now})
        val b=PcmScheduler(sink,java.util.Random(8008),true,clock={now})
        val d=BudgetDecision(isActive=true,activeObstacleId=1,threatLevel="WARNING",distCm=100f,proximity=.6f,ttc=Float.POSITIVE_INFINITY,
            volumeFactor=1f,cueMode="SHARP_PING",evidenceState="CURRENT",hazardEvidence=mapOf("frame_timestamp_s" to 0.0,"frame_timestamp_basis" to "HEALTH_MONOTONIC","hazard_type" to "OBSTACLE","calibration_trust" to "VERIFIED","evidence_status" to "CURRENT","motion_status" to "NONCLOSING","motion_uncertainty" to "VERIFIED_BOUNDED","uncertainty_provenance" to "STIPULATED_SYNTHETIC_REFERENCE_ONLY","numerical_validity" to "VALID","visual_observability" to "OBSERVABLE"))
        a.decision=d;b.decision=d
        repeat(700) { i -> now=i*.01;val fresh=d.copy(hazardEvidence=d.hazardEvidence+mapOf("frame_timestamp_s" to now));a.decision=fresh;b.decision=fresh;a.writeNextBlock();b.writeNextBlock() }
        now=7.0
        assertTrue(b.cadence.counts[0]<a.cadence.counts[0])
        val scene=com.horuseyes.app.vision.DepthPostprocessor(80,60).interpret(FloatArray(80*60) {1200f})
        org.junit.Assert.assertNull(com.horuseyes.app.vision.VisualEvidence.error(scene))
        val kin=KinematicsEngine().compute(scene,7.0)
        val selected=AuditoryBudgetManager().coordinate(scene,kin)
        val health=com.horuseyes.app.health.SystemHealth(false) {7.0}
        health.cameraFrame(1,7.0);assertTrue(health.finish(health.begin(1,7.0)!!,selected))
        b.decision=health.output()
        b.writeNextBlock();assertTrue(sink.peak>300)
        assertEquals("CRITICAL",b.cadence.safetyOverride)
        assertEquals(b.cadence.baselineInterval,b.cadence.scheduledInterval,1e-9)
    }

    @Test fun he008DisabledCadenceExactlyMatchesA0Pcm() {
        val a=ShortArray(882);val b=ShortArray(882)
        fun sink(target: ShortArray)=object: PcmSink {
            override fun write(pcm: ShortArray,offset: Int,samples: Int): Int {System.arraycopy(pcm,offset,target,0,samples);return samples}
            override fun discardQueuedPcm() {}
        }
        val old=LegacyHE008Pcm(sink(a),java.util.Random(8008));val modern=PcmScheduler(sink(b),java.util.Random(8008))
        repeat(80) { i ->
            val d=BudgetDecision(isActive=true,activeObstacleId=1,threatLevel=if(i in 30..49) "CRITICAL" else "WARNING",
                distCm=100f,proximity=.1f+(i%7)/10f,pan=if(i%2==0) -.5f else .5f,volumeFactor=1f,
                cueMode=if(i%3==0) "SHARP_PING" else "ACOUSTIC_BLUR",sensorFault=i>=60)
            old.decision=d;modern.decision=d;old.writeNextBlock();modern.writeNextBlock()
            org.junit.Assert.assertArrayEquals(a,b)
        }
    }
}
