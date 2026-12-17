package com.horuseyes.app.health

import com.google.gson.JsonParser
import com.horuseyes.app.audio.AudioSession
import com.horuseyes.app.audio.AudioSupervisor
import com.horuseyes.app.audio.PcmScheduler
import com.horuseyes.app.audio.PcmSink
import com.horuseyes.app.budget.BudgetDecision
import com.horuseyes.app.vision.DepthResult
import com.horuseyes.app.vision.VisualEvidence
import org.junit.Assert.*
import org.junit.Test
import java.util.Locale
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlin.math.abs

class SystemHealthTest {
    @Test fun freshLossResultCannotExtendRetainedHazard() {
        val clock = Clock()
        val health = SystemHealth(false) { clock.now }
        health.cameraFrame(1, 0.0)
        health.finish(checkNotNull(health.begin(1, 0.0)), critical())
        clock.now = 0.4
        health.cameraFrame(2, clock.now)
        health.finish(checkNotNull(health.begin(2, clock.now)), critical().copy(evidenceState = "STALE"))
        clock.now = 0.6
        assertEquals(Phase.DEGRADED, health.snapshot().phase)
        assertEquals("FAULT", cue(health.output()))
    }
    @Test fun hundredHealthRecoveries() {
        val clock = Clock()
        val health = SystemHealth(false) { clock.now }
        repeat(100) { cycle ->
            clock.now = cycle * 2.0
            check(health.cameraFrame(cycle + 1L, clock.now))
            check(health.finish(checkNotNull(health.begin(cycle + 1L, clock.now)), critical()))
            assertEquals(Phase.OPERATIONAL, health.snapshot().phase)
            clock.now += 0.5
            assertEquals(Phase.FAULT, health.snapshot().phase)
            clock.now += 0.11
            assertEquals("FAULT", cue(health.output()))
        }
        println("[HE-002 Kotlin] 100 health fault/recovery cycles detected at 500 ms and expired by 610 ms")
    }
    private class Clock(var now: Double = 0.0)

    private fun critical() = BudgetDecision(
        isActive = true, activeObstacleId = 7, pan = 1f, proximity = 0.8f, distCm = 35f,
        ttc = Float.POSITIVE_INFINITY, threatLevel = "CRITICAL", volumeFactor = 1f,
        evidenceState = "CURRENT", cueMode = "SHARP_PING"
    )

    private fun cue(decision: BudgetDecision): String = when {
        decision.isActive && decision.evidenceState == "STALE" -> "STALE_CRITICAL"
        decision.isActive -> decision.threatLevel
        decision.sensorFault -> "FAULT"
        else -> "SILENCE"
    }

    @Test fun sharedFaultTraces() {
        val cases = javaClass.getResourceAsStream("/he002_health_cases.json")!!.bufferedReader().use {
            JsonParser.parseReader(it).asJsonObject.getAsJsonArray("cases")
        }
        var total = 0
        for (case in cases.map { it.asJsonObject }) {
            val clock = Clock()
            val health = SystemHealth(case.get("audio").asBoolean) { clock.now }
            var ticket: Ticket? = null
            for (step in case.getAsJsonArray("steps").map { it.asJsonArray }) {
                val at = step[0].asDouble
                val event = step[1].asString
                val arg = step[2]
                val label = case.get("id").asString + " at " + at
                clock.now = at
                when (event) {
                    "camera", "work" -> {
                        assertTrue(label, health.cameraFrame(arg.asLong, at))
                        if (event == "work") ticket = checkNotNull(health.begin(arg.asLong, at))
                    }
                    "valid", "invalid" -> {
                        val key = arg.asJsonArray[0].asLong
                        val value = arg.asJsonArray[1].asString
                        assertTrue(label, health.cameraFrame(key, at))
                        val current = checkNotNull(health.begin(key, at))
                        if (event == "invalid") assertFalse(label, health.finish(current, error = value))
                        else assertTrue(label, health.finish(current, if (value == "CRITICAL") critical() else BudgetDecision()))
                    }
                    "fault_decision", "warning_update" -> {
                        val key = arg.asJsonArray[0].asLong
                        check(health.cameraFrame(key, at))
                        val current = checkNotNull(health.begin(key, at))
                        if (event == "fault_decision") {
                            val value = arg.asJsonArray[1].asString
                            assertFalse(health.finish(current, BudgetDecision(sensorFault = value == "sensor",
                                evidenceState = if (value == "evidence") "FAULT" else "CURRENT")))
                        } else {
                            assertTrue(health.finish(current, critical().copy(threatLevel = "WARNING",
                                activeObstacleId = arg.asJsonArray[1].asInt)))
                        }
                    }
                    "reject_frame" -> assertFalse(label,
                        health.cameraFrame(arg.asJsonArray[0].asLong, arg.asJsonArray[1].asDouble))
                    "obscured" -> assertTrue(label, health.cameraFrame(arg.asLong, at, visible = false))
                    "late" -> assertFalse(label, health.finish(checkNotNull(ticket), critical()))
                    "audio_fault" -> health.audioFailure()
                    "audio_pcm" -> health.audioProgress()
                    "pause" -> health.setPaused(arg.asBoolean)
                    "mute" -> health.setMuted(arg.asBoolean)
                }
                assertEquals(label, step[3].asString, health.snapshot().phase.name)
                assertEquals(label, step[4].asString, cue(health.output()))
                total++
            }
        }
        println("[HE-002 Kotlin] ${cases.size()} shared traces, $total fault-injection steps")
    }

    @Test fun independentWatchdogRejectsBlockedInference() {
        val clock = Clock()
        val health = SystemHealth(false) { clock.now }
        val worker = Executors.newSingleThreadExecutor()
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        assertTrue(health.cameraFrame(1, 0.0))
        val ticket = checkNotNull(health.begin(1, 0.0))
        val result = worker.submit<Boolean> {
            entered.countDown()
            check(release.await(2, TimeUnit.SECONDS))
            health.finish(ticket, critical())
        }
        try {
            assertTrue(entered.await(2, TimeUnit.SECONDS))
            clock.now = 0.3
            assertTrue(health.cameraFrame(2, clock.now))
            assertNull(health.begin(2, clock.now))
            clock.now = 0.55
            assertEquals(Phase.FAULT, health.snapshot().phase)
            assertEquals(listOf("INFERENCE_TIMEOUT"), health.snapshot().reasons)
            assertEquals("FAULT", cue(health.output()))
            release.countDown()
            assertFalse(result.get(2, TimeUnit.SECONDS))
            assertTrue(health.finish(checkNotNull(health.begin(2, 0.3)), BudgetDecision()))
            assertEquals(Phase.OPERATIONAL, health.snapshot().phase)
        } finally {
            release.countDown()
            worker.shutdownNow()
            assertTrue(worker.awaitTermination(2, TimeUnit.SECONDS))
        }
        println("[HE-002 Kotlin] Independent watchdog observed inference stall with advancing camera")
    }

    @Test fun visualEvidenceFaultAndRecovery() {
        val width = 64
        val height = 48
        fun gray(level: Int) = (level shl 16) or (level shl 8) or level
        val wall = IntArray(width * height) { gray(174 + 12 * (it % width) / width) }
        assertTrue(VisualEvidence.observable(wall, width, height))
        assertFalse(VisualEvidence.observable(IntArray(width * height) { gray(3) }, width, height))
        assertFalse(VisualEvidence.observable(IntArray(width * height) { gray(254) }, width, height))
        val rgba = java.nio.ByteBuffer.allocate(width * height * 4)
        for (i in 0 until rgba.limit() step 4) rgba.put(i + 3, 255.toByte())
        assertFalse(VisualEvidence.visibleRgba(rgba, width, height, width * 4, 4))
        for (i in 0 until rgba.limit() step 4) {
            rgba.put(i, 180.toByte())
            rgba.put(i + 1, 180.toByte())
            rgba.put(i + 2, 180.toByte())
        }
        assertTrue(VisualEvidence.visibleRgba(rgba, width, height, width * 4, 4))
        val raw = FloatArray(width * height) { 250f }
        val depth = DepthResult(raw, width, height, 250f, 0f, 0f, 0f, false,
            mapOf("LEFT" to 250f, "CENTER" to 250f, "RIGHT" to 250f), emptyList())
        assertNull(VisualEvidence.error(depth))
        for (sector in listOf("LEFT", "CENTER", "RIGHT")) {
            for (invalid in listOf(Float.NaN, Float.POSITIVE_INFINITY, Float.NEGATIVE_INFINITY)) {
                assertEquals("INFERENCE_ERROR", VisualEvidence.error(depth.copy(
                    sectorDists = depth.sectorDists + (sector to invalid))))
            }
            assertEquals("INFERENCE_ERROR", VisualEvidence.error(depth.copy(
                sectorDists = depth.sectorDists - sector)))
        }
        raw.fill(Float.NaN)
        assertEquals("INFERENCE_ERROR", VisualEvidence.error(depth))
        raw.fill(250f)
        for (y in 10 until 35) for (x in 24 until 31) raw[y * width + x] = Float.POSITIVE_INFINITY
        assertEquals("VISUAL_EVIDENCE", VisualEvidence.error(depth))
        raw.fill(250f)
        assertNull(VisualEvidence.error(depth))
        println("[HE-002 Kotlin] Sampled luma and disparity fault injection and recovery passed")
    }

    @Test fun audioInitDisconnectAnd100Recoveries() {
        val clock = Clock()
        val health = SystemHealth { clock.now }
        var live = 0
        var peak = 0
        var opened = 0
        var closed = 0
        var failOpen = true
        var failWrite = false
        var stall = false
        var last = ShortArray(0)
        val supervisor = AudioSupervisor(health, {
            if (failOpen) {
                failOpen = false
                error("injected device initialization failure")
            }
            live++
            peak = maxOf(peak, live)
            opened++
            object : AudioSession {
                override fun discardQueuedPcm() = Unit
                override fun write(pcm: ShortArray, offset: Int, samples: Int): Int {
                    if (failWrite) return -6
                    if (stall) return 0
                    last = pcm.copyOfRange(offset, offset + samples)
                    return samples
                }
                override fun close() {
                    live--
                    closed++
                }
            }
        }, { clock.now })
        val silent = BudgetDecision()
        supervisor.step(silent, false)
        assertTrue(health.snapshot().audioFailed)
        clock.now = 0.99
        supervisor.step(silent, false)
        assertEquals(0, opened)

        repeat(100) { index ->
            clock.now = 3.0 * index + 1.0
            failWrite = false
            stall = false
            assertTrue(supervisor.step(silent, false) > 0)
            assertFalse(health.snapshot().audioFailed)
            if (index % 2 == 0) {
                stall = true
                clock.now += 0.51
            } else failWrite = true
            assertEquals(0, supervisor.step(silent, false))
            assertTrue(health.snapshot().audioFailed)
            assertEquals(0, live)
        }
        supervisor.close()
        assertEquals(100, opened)
        assertEquals(100, closed)
        assertEquals(1, peak)
        assertTrue(last.isNotEmpty())
        println("[HE-002 Kotlin] 100 mock AudioTrack sessions opened, 100 closed, peak one live session")
    }

    @Test fun criticalCoastsThenEmitsOnlyFaultPcm() {
        val clock = Clock()
        val health = SystemHealth(false) { clock.now }
        val frames = ShortArray(PcmScheduler.BLOCK_FRAMES * 2)
        val sink = object : PcmSink {
            override fun discardQueuedPcm() = Unit
            override fun write(pcm: ShortArray, offset: Int, samples: Int): Int {
                pcm.copyInto(frames, 0, offset, offset + samples)
                return samples
            }
        }
        val scheduler = PcmScheduler(sink)
        assertTrue(health.cameraFrame(1, 0.0))
        assertTrue(health.finish(checkNotNull(health.begin(1, 0.0)), critical()))
        scheduler.decision = health.output()
        scheduler.writeNextBlock()
        val left = (frames.indices step 2).maxOf { abs(frames[it].toInt()) }
        val right = (frames.indices step 2).maxOf { abs(frames[it + 1].toInt()) }
        assertTrue(right > left * 3)
        clock.now = 0.55
        assertEquals("STALE_CRITICAL", cue(health.output()))
        clock.now = 0.6
        scheduler.decision = health.output()
        scheduler.writeNextBlock()
        assertTrue((frames.indices step 2).all { frames[it] == frames[it + 1] })
        assertTrue(frames.any { it != 0.toShort() })
        health.setPaused(true)
        scheduler.decision = health.output()
        scheduler.writeNextBlock()
        assertTrue(frames.all { it == 0.toShort() })
        println("[HE-002 Kotlin] Production PCM writer emitted localized hazard, centered fault, pause silence")
    }

    @Test fun measureHostOverhead() {
        val clock = Clock()
        val health = SystemHealth(false) { clock.now }
        val output = critical()
        val sink = object : PcmSink {
            override fun discardQueuedPcm() = Unit
            override fun write(pcm: ShortArray, offset: Int, samples: Int) = samples
        }
        val scheduler = PcmScheduler(sink)
        // Android's test compile stubs omit java.management. The host JDK runs the benchmark.
        val mx = Class.forName("java.lang.management.ManagementFactory").getMethod("getThreadMXBean").invoke(null)
        val cpuMethod = Class.forName("java.lang.management.ThreadMXBean").getMethod("getCurrentThreadCpuTime")
        fun cpuTime() = cpuMethod.invoke(mx) as Long
        val runtime = Runtime.getRuntime()
        val n = 10_000
        var frame = 0L
        fun run(withHealth: Boolean, count: Int): Triple<Double, Double, Long> {
            val samples = LongArray(count)
            val cpu = cpuTime()
            var peak = 0L
            for (i in 0 until count) {
                val at = System.nanoTime()
                if (withHealth) {
                    frame++
                    clock.now = frame * 0.03
                    check(health.cameraFrame(frame, clock.now))
                    check(health.finish(checkNotNull(health.begin(frame, clock.now)), output))
                    scheduler.decision = health.output()
                } else scheduler.decision = output
                scheduler.writeNextBlock()
                samples[i] = System.nanoTime() - at
                if (i % 100 == 0) peak = maxOf(peak, runtime.totalMemory() - runtime.freeMemory())
            }
            val cpuUs = (cpuTime() - cpu) / (1e3 * count)
            samples.sort()
            return Triple(cpuUs, samples[(count * 0.95).toInt() - 1] / 1e3, peak)
        }
        run(false, 1500)
        run(true, 1500)
        for (enabled in listOf(false, true)) {
            System.gc()
            val (cpu, latency, heap) = run(enabled, n)
            println(String.format(Locale.US,
                "[HE-002 Kotlin host] guard=%s iterations=%d cpu_us/iter=%.3f p95_us=%.3f sampled_used_heap_kib=%d",
                enabled, n, cpu, latency, heap / 1024))
        }
    }
}
