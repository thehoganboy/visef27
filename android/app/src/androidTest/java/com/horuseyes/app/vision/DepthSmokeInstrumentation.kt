package com.horuseyes.app.vision

import android.app.Activity
import android.app.Instrumentation
import android.graphics.BitmapFactory
import android.os.Bundle

class DepthSmokeInstrumentation : Instrumentation() {
    override fun onCreate(arguments: Bundle?) {
        super.onCreate(arguments)
        start()
    }

    override fun onStart() {
        try {
            val bitmap = context.assets.open("astronaut.png").use { BitmapFactory.decodeStream(it) }
            val result = DepthEngine(targetContext, researchRequested = true).use { engine ->
                check(engine.state.integrity == ModelIntegrity.VALID)
                check(engine.state.inference == InferenceAvailability.AVAILABLE)
                check(engine.state.calibration == CalibrationTrust.UNVERIFIED)
                check(runCatching { engine.inferDepth(bitmap) }.isFailure)
                val frame = engine.inferResearch(bitmap)
                check(frame.rawDisparity.size == frame.width * frame.height)
                val valid = frame.rawDisparity.filter { it.isFinite() && it > 0 }
                check(valid.isNotEmpty() && valid.max() > valid.min())
                check(frame.heatmap.any { it > 0 } && frame.projectedCm.any { it.isFinite() })
                "PASS native ORT on fixed photograph: ${frame.width}x${frame.height}, " +
                    "calibration=${frame.calibration}, valid=${valid.size}, latencyMs=${frame.latencyMs}"
            }
            DepthEngine(targetContext).use { engine ->
                check(engine.state.inference == InferenceAvailability.AVAILABLE)
                check(runCatching { engine.inferDepth(bitmap) }.isFailure)
                check(runCatching { engine.inferResearch(bitmap) }.isFailure)
            }
            finish(Activity.RESULT_OK, Bundle().apply { putString("stream", "\n$result\n") })
        } catch (failure: Throwable) {
            finish(Activity.RESULT_CANCELED, Bundle().apply { putString("stream", "\n" + failure.stackTraceToString()) })
        }
    }
}
