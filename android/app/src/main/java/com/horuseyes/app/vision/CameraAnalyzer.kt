package com.horuseyes.app.vision

import android.graphics.Bitmap
import android.graphics.Matrix
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import com.horuseyes.app.Config
import com.horuseyes.app.budget.AuditoryBudgetManager
import com.horuseyes.app.budget.BudgetDecision
import com.horuseyes.app.health.SystemHealth
import com.horuseyes.app.health.Ticket
import com.horuseyes.app.kinematics.KinematicsEngine
import com.horuseyes.app.kinematics.KinematicsResult
import java.util.concurrent.Executor
import java.util.concurrent.atomic.AtomicLong

internal data class Telemetry(
    val key: Long, val depth: DepthResult, val kinematics: KinematicsResult,
    val decision: BudgetDecision, val fps: Float, val latencyMs: Float
)

/** CameraX ingress stays independent of the single inference executor. */
internal class CameraAnalyzer(
    private val health: SystemHealth,
    private val sequence: AtomicLong,
    private val sourceTimestamp: AtomicLong,
    private val inferenceExecutor: Executor,
    private val model: () -> DepthEngine?,
    private val scale: () -> Float,
    private val research: Boolean,
    private val onResearch: (ResearchDepthFrame) -> Unit,
    private val modelFailed: () -> Unit,
    private val onTelemetry: (Telemetry) -> Unit
) : ImageAnalysis.Analyzer {
    @Volatile var enabled = true
    var onInertialFrame: ((ImageProxy,Long,Double,Long) -> Unit)? = null
    var physicalCapture: com.horuseyes.app.research.PhysicalCaptureController? = null

    private var lastTimestamp: Long? = null
    private var stableAeFrames=0
    private var fps = 30f
    private var generation: Long? = null
    private var kinematics = KinematicsEngine()
    private var budget = AuditoryBudgetManager()
    private val pixels = IntArray(Config.INPUT_WIDTH * Config.INPUT_HEIGHT)

    override fun analyze(image: ImageProxy) {
        val arrivalElapsed=android.os.SystemClock.elapsedRealtimeNanos()
        var ticket: Ticket? = null
        var physical: com.horuseyes.app.research.PhysicalCaptureController.Frame? = null
        try {
            if (!enabled) return
            val timestamp = image.imageInfo.timestamp
            val previous = lastTimestamp
            val lastSource = sourceTimestamp.get()
            if (timestamp <= 0 || timestamp <= lastSource) return
            sourceTimestamp.set(timestamp)
            lastTimestamp = timestamp
            // Legacy capturedAt is callback arrival in the health clock, not exposure.
            val capturedAt = health.clock()
            val key = sequence.incrementAndGet()
            physical=physicalCapture?.take(image,key,capturedAt,arrivalElapsed)
            val rgba = image.planes.firstOrNull()
            val visible = rgba != null && VisualEvidence.visibleRgba(
                rgba.buffer, image.width, image.height, rgba.rowStride, rgba.pixelStride
            )
            if (!health.cameraFrame(key, capturedAt, visible)) {
                physicalCapture?.complete(physical,null,null,"HEALTH_NOT_ACCEPTING");return
            }
            try { onInertialFrame?.invoke(image,key,capturedAt,arrivalElapsed) }
            catch (failure: Exception) { android.util.Log.w("HE006","Research ingress unavailable",failure) }
            val engine = model()?.takeIf { it.state.canRun(research) } ?: run {
                physicalCapture?.complete(physical,null,null,"MODEL_UNAVAILABLE");return
            }
            val accepted = health.begin(key, capturedAt) ?: run {
                physicalCapture?.complete(physical,null,engine.researchIdentity(),"INFERENCE_BUSY");return
            }
            ticket = accepted

            val raw = physical?.bitmap ?: image.toBitmap()
            val rotation = image.imageInfo.rotationDegrees
            val aligned = if (rotation == 0) raw else Bitmap.createBitmap(
                raw, 0, 0, raw.width, raw.height, Matrix().apply { postRotate(rotation.toFloat()) }, true
            )
            val input = Bitmap.createScaledBitmap(aligned, Config.INPUT_WIDTH, Config.INPUT_HEIGHT, true)
            if (previous != null) {
                val dt = (timestamp - previous) / 1e9
                if (dt > 0.001) fps = 0.20f * (1.0 / dt).toFloat() + 0.80f * fps
            }
            val frameFps = fps
            // Actual capture metadata, not a fabricated walking velocity or IMU cue.
            // Missing AE metadata keeps motion UNKNOWN; static/special hazards remain eligible.
            val ae = androidx.camera.core.impl.CameraCaptureResults.retrieveCameraCaptureResult(image.imageInfo)?.aeState?.name
            stableAeFrames=if(ae=="CONVERGED" || ae=="LOCKED") stableAeFrames+1 else 0
            val exposureSettled=stableAeFrames>=Config.FLASH_AE_SETTLE_FRAMES
            val capture=physical
            inferenceExecutor.execute { runInference(accepted, engine, input, frameFps, exposureSettled, timestamp/1e9,capture) }
        } catch (failure: Exception) {
            ticket?.let { health.finish(it, error = "INFERENCE_ERROR") }
            physicalCapture?.complete(physical,null,null,"FRAME_PREPARATION_ERROR")
            android.util.Log.e("CameraAnalyzer", "Frame preparation failed", failure)
        } finally {
            image.close()
        }
    }

    private fun runInference(ticket: Ticket, engine: DepthEngine, input: Bitmap, fps: Float, motionObservable: Boolean, measurementTime: Double,
        physical: com.horuseyes.app.research.PhysicalCaptureController.Frame?) {
        try {
            if (!health.canComplete(ticket)) return
            if (research) {
                val measurement = engine.inferResearch(input)
                physicalCapture?.complete(physical,measurement,engine.researchIdentity(),"SAME_FRAME_RESEARCH")
                if (health.finishResearch(ticket)) onResearch(measurement)
                return
            }
            input.getPixels(pixels, 0, input.width, 0, 0, input.width, input.height)
            if (!VisualEvidence.observable(pixels, input.width, input.height)) {
                health.finish(ticket, error = "VISUAL_EVIDENCE")
                return
            }
            engine.scaleFactor = scale()
            val depth = engine.inferDepth(input)
            if (!health.canComplete(ticket)) return
            val error = VisualEvidence.error(depth)
            if (error != null) {
                health.finish(ticket, error = error)
                return
            }
            if (generation != ticket.generation) {
                kinematics = KinematicsEngine()
                budget = AuditoryBudgetManager()
                generation = ticket.generation
            }
            val motion = kinematics.compute(depth, ticket.capturedAt,motionObservable,measurementTime,"CAMERAX_IMAGE_TIMESTAMP")
            val decision = budget.coordinate(depth, motion)
            if (health.finish(ticket, decision)) {
                onTelemetry(Telemetry(ticket.key, depth, motion, decision, fps,
                    ((health.clock() - ticket.capturedAt) * 1000).toFloat()))
            } else generation = null
        } catch (failure: Exception) {
            health.finish(ticket, error = "INFERENCE_ERROR")
            generation = null
            modelFailed()
            android.util.Log.e("CameraAnalyzer", "Inference failed", failure)
        } finally {
            physicalCapture?.complete(physical,null,engine.researchIdentity(),"CANCELLED_OR_INFERENCE_ERROR")
            health.discard(ticket)
        }
    }
}
