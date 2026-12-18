package com.horuseyes.app

import android.Manifest
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.os.Build
import android.os.Bundle
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.util.Log
import android.util.Size
import android.view.View
import android.view.WindowManager
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.camera.core.Camera
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.Preview
import androidx.camera.core.UseCase
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.core.content.ContextCompat
import com.horuseyes.app.audio.SpatialAudioEngine
import com.horuseyes.app.databinding.ActivityMainBinding
import com.horuseyes.app.health.HealthSnapshot
import com.horuseyes.app.health.Phase
import com.horuseyes.app.health.SystemHealth
import com.horuseyes.app.vision.CameraAnalyzer
import com.horuseyes.app.vision.DepthEngine
import com.horuseyes.app.vision.Telemetry
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong

class MainActivity : AppCompatActivity() {
    private lateinit var binding: ActivityMainBinding
    private val cameraExecutor = Executors.newSingleThreadExecutor()
    private val inferenceExecutor = Executors.newSingleThreadExecutor()
    private val watchdog = Executors.newSingleThreadScheduledExecutor()
    private val health = SystemHealth()
    private val audio = SpatialAudioEngine(health)
    private val sequence = AtomicLong()
    private val sourceTimestamp = AtomicLong(Long.MIN_VALUE)
    private val modelPending = AtomicBoolean()
    private val uiPending = AtomicBoolean()

    @Volatile private var depthEngine: DepthEngine? = null
    @Volatile private var modelReady = false
    @Volatile private var modelRetryAt = Double.NEGATIVE_INFINITY
    @Volatile private var telemetry: Telemetry? = null
    @Volatile private var currentScale = Config.DEFAULT_DIST_SCALE
    @Volatile private var destroyed = false

    // The main thread owns CameraX binding and UI state.
    private var cameraProvider: ProcessCameraProvider? = null
    private var boundCamera: Camera? = null
    private var useCases = emptyArray<UseCase>()
    private var analyzer: CameraAnalyzer? = null
    private var bindingPending = false
    private var cameraRetryAt = Double.NEGATIVE_INFINITY
    private var hapticAt = Double.NEGATIVE_INFINITY
    private var foreground = false
    private var paused = false
    private var muted = false

    private val cameraPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) bindCamera() else health.cameraFailure()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)
        controls()
        audio.start()
        watchdog.scheduleWithFixedDelay(::watch, 0, Config.HEALTH_CHECK_MS, TimeUnit.MILLISECONDS)
        if (!hasCameraPermission()) cameraPermission.launch(Manifest.permission.CAMERA)
    }

    override fun onStart() {
        super.onStart()
        foreground = true
        health.setPaused(paused)
        if (hasCameraPermission() && boundCamera == null) bindCamera()
    }

    override fun onStop() {
        foreground = false
        health.setPaused(true)
        super.onStop()
    }

    private fun controls() {
        binding.btnStartStop.setOnClickListener {
            paused = !paused
            health.setPaused(paused || !foreground)
            binding.btnStartStop.text = if (paused) "START" else "STOP"
            binding.btnStartStop.backgroundTintList = ColorStateList.valueOf(
                if (paused) 0xFF10B981.toInt() else 0xFFEF4444.toInt()
            )
        }
        binding.btnMute.setOnClickListener {
            muted = !muted
            health.setMuted(muted)
            binding.btnMute.text = if (muted) "🔇 TẮT" else "🔊 ÂM"
        }
        binding.btnScaleDown.setOnClickListener { setScale(currentScale - 0.05f) }
        binding.btnScaleUp.setOnClickListener { setScale(currentScale + 0.05f) }
        binding.btnScaleReset.setOnClickListener { setScale(Config.DEFAULT_DIST_SCALE) }
    }

    private fun setScale(value: Float) {
        currentScale = value.coerceIn(0.50f, 2.00f)
        binding.btnScaleReset.text = String.format(Locale.US, "%.2fx", currentScale)
    }

    private fun hasCameraPermission(): Boolean =
        ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

    private fun watch() {
        if (destroyed) return
        if (!modelReady && health.clock() >= modelRetryAt && modelPending.compareAndSet(false, true)) {
            inferenceExecutor.execute {
                try {
                    if (!destroyed) {
                        closeModel()
                        depthEngine = DepthEngine(this, "midas_small.onnx")
                        modelReady = true
                    }
                } catch (failure: Exception) {
                    health.inferenceFailed()
                    Log.e("MainActivity", "Depth initialization failed", failure)
                } catch (failure: LinkageError) {
                    health.inferenceFailed()
                    Log.e("MainActivity", "Depth runtime unavailable", failure)
                } finally {
                    modelRetryAt = health.clock() + Config.HEALTH_RETRY_SEC
                    modelPending.set(false)
                }
            }
        }
        health.snapshot()
        if (uiPending.compareAndSet(false, true)) runOnUiThread {
            try {
                if (!destroyed) {
                    val status = health.snapshot()
                    render(status)
                    if (foreground && !paused && "CAMERA" in status.reasons && hasCameraPermission()) bindCamera()
                    if (foreground && status.phase != Phase.PAUSED && status.audioFailed) vibrate()
                }
            } finally {
                uiPending.set(false)
            }
        }
    }

    private fun bindCamera() {
        if (destroyed || !foreground || bindingPending || health.clock() < cameraRetryAt) return
        bindingPending = true
        try {
            val future = ProcessCameraProvider.getInstance(this)
            future.addListener({
                try {
                    if (destroyed || !foreground) return@addListener
                    val provider = future.get()
                    val preview = Preview.Builder().setTargetResolution(Size(Config.CAM_WIDTH, Config.CAM_HEIGHT))
                        .build().also { it.setSurfaceProvider(binding.previewView.surfaceProvider) }
                    val analysis = ImageAnalysis.Builder().setTargetResolution(Size(Config.CAM_WIDTH, Config.CAM_HEIGHT))
                        .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                        .setOutputImageFormat(ImageAnalysis.OUTPUT_IMAGE_FORMAT_RGBA_8888).build()
                    val next = CameraAnalyzer(health, sequence, sourceTimestamp, inferenceExecutor, { if (modelReady) depthEngine else null },
                        { currentScale }, ::retireModel) { telemetry = it }
                    analyzer?.enabled = false
                    boundCamera?.cameraInfo?.cameraState?.removeObservers(this)
                    if (useCases.isNotEmpty()) cameraProvider?.unbind(*useCases)
                    analysis.setAnalyzer(cameraExecutor, next)
                    useCases = arrayOf(preview, analysis)
                    cameraProvider = provider
                    analyzer = next
                    boundCamera = provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, *useCases)
                    boundCamera?.cameraInfo?.cameraState?.observe(this) { state ->
                        if (state.error != null) health.cameraFailure()
                    }
                } catch (failure: Exception) {
                    health.cameraFailure()
                    Log.e("MainActivity", "Camera binding failed", failure)
                } finally {
                    cameraRetryAt = health.clock() + Config.HEALTH_RETRY_SEC
                    bindingPending = false
                }
            }, ContextCompat.getMainExecutor(this))
        } catch (failure: Exception) {
            health.cameraFailure()
            cameraRetryAt = health.clock() + Config.HEALTH_RETRY_SEC
            bindingPending = false
            Log.e("MainActivity", "Camera provider unavailable", failure)
        }
    }

    /** Called on the inference executor, after the failing native operation returns. */
    private fun retireModel() {
        modelReady = false
        modelRetryAt = health.clock() + Config.HEALTH_RETRY_SEC
        try {
            closeModel()
        } catch (failure: Exception) {
            Log.e("MainActivity", "Depth session close failed", failure)
        }
    }

    private fun closeModel() {
        depthEngine?.close()
        depthEngine = null
    }

    private fun vibrate() {
        val now = health.clock()
        if (now < hapticAt) return
        hapticAt = now + Config.HEALTH_RETRY_SEC
        val vibrator = if (Build.VERSION.SDK_INT >= 31) getSystemService(VibratorManager::class.java)?.defaultVibrator
            else getSystemService(Vibrator::class.java)
        try {
            if (vibrator?.hasVibrator() == true) {
                vibrator.vibrate(VibrationEffect.createOneShot(140, VibrationEffect.DEFAULT_AMPLITUDE))
            }
        } catch (failure: SecurityException) {
            Log.w("MainActivity", "Haptic fallback unavailable", failure)
        }
    }

    private fun render(status: HealthSnapshot) {
        val fresh = telemetry?.takeIf { it.key == status.frameKey }
        binding.tvStatusBadge.text = status.phase.name + if (status.muted) " · MUTED" else ""
        binding.tvStatusBadge.setTextColor(
            if (status.phase == Phase.OPERATIONAL) 0xFF00E676.toInt() else 0xFFF59E0B.toInt()
        )
        binding.overlayView.isPaused = status.phase == Phase.PAUSED
        binding.overlayView.visibility =
            if (fresh != null || status.phase == Phase.PAUSED) View.VISIBLE else View.INVISIBLE
        if (fresh != null) {
            binding.overlayView.updateTelemetry(fresh.depth, fresh.kinematics, status.decision, fresh.fps, fresh.latencyMs)
        }
        val decision = status.decision
        val range = if (decision.distCm.isFinite()) String.format(Locale.US, "%.0f cm", decision.distCm) else "--"
        binding.tvTelemetry.text = when {
            decision.evidenceState == "STALE" -> "CRITICAL · VỊ TRÍ CUỐI · " + range
            fresh != null -> String.format(Locale.US, "FPS: %.0f | %.0f ms | %s | %s",
                fresh.fps, fresh.latencyMs, range,
                if (decision.isActive) decision.threatLevel else "ĐƯỜNG CHƯA XÁC MINH")
            else -> "ĐƯỜNG CHƯA XÁC MINH"
        }
        binding.tvCorridor.text = status.reasons.joinToString(" · ").ifEmpty { decision.guidanceState }
    }

    override fun onDestroy() {
        destroyed = true
        health.setPaused(true)
        watchdog.shutdownNow()
        audio.stop()
        analyzer?.enabled = false
        boundCamera?.cameraInfo?.cameraState?.removeObservers(this)
        if (useCases.isNotEmpty()) cameraProvider?.unbind(*useCases)
        cameraExecutor.shutdown()
        inferenceExecutor.execute { retireModel() }
        inferenceExecutor.shutdown()
        super.onDestroy()
    }
}
