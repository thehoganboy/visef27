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
import com.horuseyes.app.vision.ResearchDepthFrame
import com.horuseyes.app.vision.DepthModelState
import com.horuseyes.app.vision.ModelConfigurationError
import com.horuseyes.app.vision.ModelIntegrity
import com.horuseyes.app.vision.InferenceAvailability
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong

class MainActivity : AppCompatActivity() {
    private var physical: com.horuseyes.app.research.PhysicalCaptureController? = null
    private var inertial: com.horuseyes.app.research.ResearchImuManager? = null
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

    private var research = false
    private var captureResearch = false
    @Volatile private var researchSummary: String? = null
    @Volatile private var depthState: DepthModelState? = null
    @Volatile private var fixedModelFailure = false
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
        val physicalRequested=(applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE)!=0 && intent.getBooleanExtra("physical_benchmark",false)
        if ((applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0 && (intent.getBooleanExtra("imu_geometry_research",false) || physicalRequested)) {
            inertial=com.horuseyes.app.research.ResearchImuManager(this,intent.getBooleanExtra("capture_inertial",false))
        }
        research = (applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0 &&
            (intent.getBooleanExtra("depth_research", false) || physicalRequested)
        if(physicalRequested) try {physical=com.horuseyes.app.research.PhysicalCaptureController(this) {inertial}}
            catch(e: Exception) {android.widget.Toast.makeText(this,"HE009 storage unavailable: $e",android.widget.Toast.LENGTH_LONG).show()}
        captureResearch = research && intent.getBooleanExtra("capture_depth", false)
        health.configureDepth(research)
        if (research) {
            binding.btnMute.isEnabled = false
            binding.btnScaleDown.isEnabled = false
            binding.btnScaleUp.isEnabled = false
            binding.btnScaleReset.isEnabled = false
            if (captureResearch) java.io.File(noBackupFilesDir, "depth-research.json").delete()
        } else audio.start()
        controls()
        watchdog.scheduleWithFixedDelay(::watch, 0, Config.HEALTH_CHECK_MS, TimeUnit.MILLISECONDS)
        if (!hasCameraPermission()) cameraPermission.launch(Manifest.permission.CAMERA)
    }

    override fun onStart() {
        super.onStart()
        foreground = true
        if(!paused) physical?.resume()
        if (!paused) inertial?.start()
        health.setPaused(paused)
        if (hasCameraPermission() && boundCamera == null) bindCamera()
    }

    override fun onStop() {
        foreground = false
        physical?.pause()
        inertial?.stop()
        health.setPaused(true)
        super.onStop()
    }

    private fun controls() {
        binding.btnStartStop.setOnClickListener {
            paused = !paused
            if(paused) physical?.pause() else physical?.resume()
            if (paused || !foreground) inertial?.stop() else inertial?.start()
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
        if (!modelReady && !fixedModelFailure && health.clock() >= modelRetryAt && modelPending.compareAndSet(false, true)) {
            inferenceExecutor.execute {
                try {
                    if (!destroyed) {
                        closeModel()
                        val engine = DepthEngine(this, "midas_small.onnx", research)
                        depthEngine = engine
                        depthState = engine.state
                        health.configureDepth(research, if (!research && !engine.state.canRun(false))
                            "CALIBRATION_UNVERIFIED" else null)
                        modelReady = true
                    }
                } catch (failure: ModelConfigurationError) {
                    fixedModelFailure = true
                    depthState = DepthModelState(ModelIntegrity.INVALID, InferenceAvailability.UNAVAILABLE, null)
                    health.configureDepth(research, "MODEL_ASSET_INVALID")
                    Log.e("MainActivity", "Depth asset invalid", failure)
                } catch (failure: Exception) {
                    fixedModelFailure = true
                    depthState = DepthModelState(ModelIntegrity.UNKNOWN, InferenceAvailability.UNAVAILABLE, null)
                    health.configureDepth(research, "MODEL_INITIALIZATION_UNAVAILABLE")
                    Log.e("MainActivity", "Depth initialization unavailable until restart", failure)
                } catch (failure: LinkageError) {
                    fixedModelFailure = true
                    depthState = DepthModelState(ModelIntegrity.UNKNOWN, InferenceAvailability.UNAVAILABLE, null)
                    health.configureDepth(research, "MODEL_RUNTIME_UNAVAILABLE")
                    Log.e("MainActivity", "Depth runtime unavailable until restart", failure)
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
                        { currentScale }, research, ::recordResearch, ::retireModel) { telemetry = it }
                    next.onInertialFrame = { image,key,arrival,elapsed -> inertial?.frame(image,key,arrival,elapsed) }
                    next.physicalCapture=physical
                    analyzer?.enabled = false
                    boundCamera?.cameraInfo?.cameraState?.removeObservers(this)
                    if (useCases.isNotEmpty()) cameraProvider?.unbind(*useCases)
                    analysis.setAnalyzer(cameraExecutor, next)
                    useCases = arrayOf(preview, analysis)
                    cameraProvider = provider
                    analyzer = next
                    boundCamera = provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, *useCases)
                    boundCamera?.let { inertial?.configureCamera(it.cameraInfo) }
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

    private fun recordResearch(frame: ResearchDepthFrame) {
        researchSummary = String.format(Locale.US, "%s · %.1f ms · %dx%d",
            frame.calibration, frame.latencyMs, frame.width, frame.height)
        if (!captureResearch) return
        captureResearch = false
        // One opt-in artifact in app-private, non-backed-up storage. Never feeds the coordinator.
        try {
            val json = org.json.JSONObject()
                .put("mode", "RESEARCH").put("model_id", frame.modelId)
                .put("calibration_status", frame.calibration.name).put("latency_ms", frame.latencyMs)
                .put("width", frame.width).put("height", frame.height)
                .put("raw_disparity", org.json.JSONArray(frame.rawDisparity.map { if (it.isFinite()) it else null }))
                .put("heatmap", org.json.JSONArray(frame.heatmap.toList()))
                .put("projected_cm", org.json.JSONArray(frame.projectedCm.map { if (it.isFinite()) it else null }))
            val destination = android.util.AtomicFile(java.io.File(noBackupFilesDir, "depth-research.json"))
            val stream = destination.startWrite()
            try {
                stream.write(json.toString().toByteArray(Charsets.UTF_8))
                destination.finishWrite(stream)
            } catch (failure: Exception) {
                destination.failWrite(stream)
                throw failure
            }
        } catch (failure: Exception) {
            Log.e("MainActivity", "Research capture could not be saved", failure)
        }
    }

    private fun render(status: HealthSnapshot) {
        if (research) {
            binding.tvStatusBadge.text = "RESEARCH · " + status.phase.name
            binding.tvStatusBadge.setTextColor(0xFFF59E0B.toInt())
            binding.overlayView.visibility = View.INVISIBLE
            binding.tvTelemetry.text = researchSummary ?: "ĐANG CHỜ DỮ LIỆU NGHIÊN CỨU"
            binding.tvCorridor.text = status.reasons.joinToString(" · ")
            return
        }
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
        val reasons = status.reasons.joinToString(" · ").ifEmpty { decision.guidanceState }
        val availability = depthState?.takeIf { it.calibration == com.horuseyes.app.vision.CalibrationTrust.UNVERIFIED }
        binding.tvCorridor.text = if (availability == null) reasons else "$reasons · RAW ${availability.inference}"
    }

    override fun onDestroy() {
        destroyed = true
        physical?.close()
        inertial?.close()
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
