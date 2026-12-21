package com.horuseyes.app.vision

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Rect
import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import com.horuseyes.app.Config
import com.horuseyes.app.math.PchipInterpolator
import java.io.ByteArrayOutputStream
import java.nio.FloatBuffer
import java.util.ArrayDeque
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

/**
 * Cấu trúc thông tin một vật cản được phát hiện trong không gian 3D.
 */
data class Obstacle(
    var id: Int,
    val x: Int,
    val y: Int,
    val bbox: Rect,
    val pan: Float,
    var distCm: Float,
    var proximity: Float,
    var uncertaintyScore: Float,
    val isWall: Boolean = false,
    val modeText: String = ""
)

/**
 * Kết quả phân tích độ sâu toàn diện của một khung hình.
 */
data class DepthResult(
    val rawDisparity: FloatArray,
    val width: Int,
    val height: Int,
    val distCm: Float,
    val pan: Float,
    val proximity: Float,
    val uncertaintyScore: Float,
    val isSaturated: Boolean,
    val sectorDists: Map<String, Float>,
    val allObstacles: List<Obstacle>
)

internal enum class CalibrationTrust { VERIFIED, UNVERIFIED }
internal enum class ModelIntegrity { VALID, INVALID, UNKNOWN }
internal enum class InferenceAvailability { AVAILABLE, UNAVAILABLE }
internal data class DepthModelState(
    val integrity: ModelIntegrity,
    val inference: InferenceAvailability,
    val calibration: CalibrationTrust?
) {
    fun canRun(research: Boolean): Boolean =
        integrity == ModelIntegrity.VALID && inference == InferenceAvailability.AVAILABLE &&
            (research || calibration == CalibrationTrust.VERIFIED)
    fun canProvideMetricEvidence(research: Boolean): Boolean = !research && canRun(false)
}

internal data class ResearchDepthFrame(
    val modelId: String, val calibration: CalibrationTrust, val width: Int, val height: Int,
    val rawDisparity: FloatArray, val heatmap: IntArray, val projectedCm: FloatArray, val latencyMs: Double,
    val timingsMs: Map<String,Double> = emptyMap()
)
internal class ModelConfigurationError(message: String, cause: Throwable? = null) : Exception(message, cause)

/**
 * Engine suy luận độ sâu đơn mục (Monocular Depth Estimation) trên vi xử lý biên ARM64.
 * Tương đồng toán học 1:1 với Spatial Engine v8 của bản Python desktop:
 * - Khung hình đầu vào chuẩn Portrait 192x256 (tỷ lệ 3:4 chuẩn Camera)
 * - MiDaS_small ONNX Runtime Mobile
 * - Chuẩn hóa PCHIP Spline
 * - Nhận diện 4 kịch bản: Bão hòa thấu kính (<15cm), Phòng trống/An toàn (>1.5m),
 *   Vật cản nổi bật (Saliency + Ring Contrast Step + Sobel Edge Gradient),
 *   Vách tường phẳng hành lang (Planar Frontal Wall).
 */
class DepthEngine(context: Context, modelAssetName: String = "midas_small.onnx",
                  researchRequested: Boolean = false) : AutoCloseable {
    private val research = researchRequested &&
        (context.applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0
    internal val modelId = "android/app/src/main/assets/$modelAssetName"
    internal val state: DepthModelState

    private val env: OrtEnvironment
    private val session: OrtSession
    private val sessionOptions: OrtSession.SessionOptions
    private var sessionClosed = false
    private val interpolator = PchipInterpolator()

    val inW = Config.INPUT_WIDTH   // 192
    val inH = Config.INPUT_HEIGHT  // 256
    private val totalPixels = inW * inH

    @Volatile
    var scaleFactor: Float = Config.DEFAULT_DIST_SCALE

    // Bộ nhớ đệm Tensor đầu vào NCHW: 1 x 3 x 256 x 192
    private val inputBuffer: FloatBuffer = FloatBuffer.allocate(1 * 3 * inH * inW)
    private val pixelArray = IntArray(totalPixels)
    private val inputTensorShape = longArrayOf(1, 3, inH.toLong(), inW.toLong())

    // Tên input từ đồ thị mô hình ONNX
    private val inputName: String
    private var captureIdentity: Map<String,Any?> = emptyMap()
    internal fun researchIdentity()=captureIdentity
    private val mean: FloatArray
    private val std: FloatArray
    private val inputScale: Float

    init {
        val manifest = try {
            context.assets.open("depth-model-manifest.json").bufferedReader().use {
                org.json.JSONObject(it.readText())
            }
        } catch (failure: Exception) {
            throw ModelConfigurationError("Missing or invalid model manifest", failure)
        }
        val spec = manifest.getJSONObject("models").getJSONObject(modelId)
        captureIdentity=mapOf("model_id" to modelId,"sha256" to spec.getString("sha256"),"input_shape" to spec.getJSONArray("input_shape").toString(),
            "preprocessing" to spec.getJSONObject("preprocessing").toString(),"calibration_status" to spec.getString("calibration_compatibility"),"integrity" to "VALID_AFTER_INITIALIZATION")
        val preprocessing = spec.getJSONObject("preprocessing")
        check(preprocessing.getString("color") == "RGB" &&
            preprocessing.getString("layout") == "NCHW" &&
            preprocessing.getString("resize") == "bilinear fixed input geometry")
        val shape = spec.getJSONArray("input_shape")
        check(shape.length() == inputTensorShape.size &&
            inputTensorShape.indices.all { shape.getLong(it) == inputTensorShape[it] })
        mean = FloatArray(3) { preprocessing.getJSONArray("mean").getDouble(it).toFloat() }
        std = FloatArray(3) { preprocessing.getJSONArray("std").getDouble(it).toFloat() }
        inputScale = preprocessing.getDouble("scale").toFloat()
        val trust = if (spec.getString("calibration_compatibility") == "VERIFIED" &&
            spec.optString("calibration_version") == manifest.getString("calibration_version")
        ) CalibrationTrust.VERIFIED else CalibrationTrust.UNVERIFIED
        check(spec.getJSONArray("external_data").length() == 0) { "External Android weights unsupported" }
        val modelBytes = try {
            loadModelFromAssets(context, modelAssetName, spec.getString("sha256"), spec.getInt("bytes"))
        } catch (failure: Exception) {
            throw ModelConfigurationError("Invalid or missing model asset: $modelAssetName", failure)
        }
        env = OrtEnvironment.getEnvironment()
        val opts = OrtSession.SessionOptions()
        try {
            opts.setIntraOpNumThreads(4)
            opts.setOptimizationLevel(OrtSession.SessionOptions.OptLevel.ALL_OPT)
            val opened = env.createSession(modelBytes, opts)
            try {
                val signature = opened.inputInfo.values.single().info as ai.onnxruntime.TensorInfo
                check(signature.shape.contentEquals(inputTensorShape)) { "Model input signature mismatch" }
                inputName = opened.inputNames.single()
                check(inputName == spec.getString("input_name")) { "Model input name mismatch" }
            } catch (failure: Throwable) {
                opened.close()
                throw failure
            }
            session = opened
            sessionOptions = opts
            state = DepthModelState(ModelIntegrity.VALID, InferenceAvailability.AVAILABLE, trust)
        } catch (failure: Throwable) {
            opts.close()
            throw failure
        }
    }

    private fun loadModelFromAssets(context: Context, assetName: String, expected: String, size: Int): ByteArray {
        context.assets.open(assetName).use { inputStream ->
            val buffer = ByteArrayOutputStream()
            val data = ByteArray(16384)
            var nRead: Int
            while (inputStream.read(data, 0, data.size).also { nRead = it } != -1) {
                buffer.write(data, 0, nRead)
            }
            val bytes = buffer.toByteArray()
            val actual = java.security.MessageDigest.getInstance("SHA-256").digest(bytes)
                .joinToString("") { "%02x".format(it) }
            check(bytes.size == size && actual == expected) { "Model asset checksum mismatch: $assetName" }
            return bytes
        }
    }

    /**
     * Suy luận độ sâu từ Bitmap (192x256 ARGB_8888 portrait).
     */
    @Synchronized
    fun inferDepth(bitmap: Bitmap): DepthResult {
        check(state.canProvideMetricEvidence(research)) { "Metric depth requires verified production calibration" }
        return interpret(rawInference(bitmap))
    }

    @Synchronized
    internal fun inferResearch(bitmap: Bitmap): ResearchDepthFrame {
        check(research && state.canRun(true)) { "Research inference requires explicit debug opt-in" }
        val start = System.nanoTime()
        var timings=emptyMap<String,Double>()
        val raw = rawInference(bitmap) {timings=it}
        val latency = (System.nanoTime() - start) / 1e6
        val postStart=System.nanoTime()
        val valid = raw.filter { it.isFinite() && it > 0 }
        val minimum = valid.minOrNull() ?: 0f
        val span = max(1e-6f, (valid.maxOrNull() ?: minimum) - minimum)
        val heatmap = IntArray(raw.size) { i ->
            if (raw[i].isFinite() && raw[i] > 0) ((raw[i] - minimum) / span * 255).toInt() else 0
        }
        val projected = FloatArray(raw.size) { i ->
            if (raw[i].isFinite() && raw[i] > 0) interpolator.interpolate(raw[i]) else Float.NaN
        }
        return ResearchDepthFrame(modelId, checkNotNull(state.calibration), inW, inH, raw, heatmap, projected, latency,
            timings+mapOf("postprocessing" to (System.nanoTime()-postStart)/1e6))
    }

    private fun rawInference(bitmap: Bitmap,profile: ((Map<String,Double>)->Unit)?=null): FloatArray {
        val start=if(profile!=null) System.nanoTime() else 0L
        val scaledBitmap = if (bitmap.width != inW || bitmap.height != inH) {
            Bitmap.createScaledBitmap(bitmap, inW, inH, true)
        } else {
            bitmap
        }

        // 1. Tiền xử lý ImageNet: Chuẩn hóa Planar NCHW [1, 3, 256, 192]
        scaledBitmap.getPixels(pixelArray, 0, inW, 0, 0, inW, inH)
        inputBuffer.clear()

        for (channel in 0..2) {
            val shift = (2 - channel) * 8
            for (pixel in pixelArray) {
                val normalized = ((pixel shr shift) and 0xFF) * inputScale
                inputBuffer.put((normalized - mean[channel]) / std[channel])
            }
        }
        inputBuffer.flip()

        // 2. Chạy ONNX Model Forward Pass
        val tensor = OnnxTensor.createTensor(env, inputBuffer, inputTensorShape)
        val rawDisparity = FloatArray(totalPixels)

        tensor.use { onnxTensor ->
            val before=if(profile!=null) System.nanoTime() else 0L
            val results = session.run(mapOf(inputName to onnxTensor))
            val after=if(profile!=null) System.nanoTime() else 0L
            results.use { outputMap ->
                val outputTensor = outputMap[0] as? OnnxTensor ?: error("Expected tensor disparity")
                val output = outputTensor.floatBuffer
                check(output.remaining() == totalPixels) { "Unexpected disparity dimensions" }
                output.get(rawDisparity)
            }
            profile?.invoke(mapOf("preprocessing" to (before-start)/1e6,"model_inference_only" to (after-before)/1e6))
        }
        return rawDisparity
    }

    private val postprocessor by lazy { DepthPostprocessor(inW,inH) }
    private fun interpret(rawDisparity: FloatArray): DepthResult = postprocessor.interpret(rawDisparity,scaleFactor)

    @Synchronized override fun close() {
        if (!sessionClosed) {
            session.close()
            sessionClosed = true
        }
        sessionOptions.close()
    }
}
