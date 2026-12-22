package com.horuseyes.app.research

import android.app.Activity
import android.graphics.Bitmap
import android.widget.*
import android.view.Gravity
import androidx.camera.core.ImageProxy
import com.horuseyes.app.vision.ResearchDepthFrame
import com.horuseyes.app.Config
import java.io.ByteArrayOutputStream
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/** Constructed only after explicit Debug opt-in. Never publishes a safety decision. */
internal class PhysicalCaptureController(private val activity: Activity,private val imu: ()->ResearchImuManager?) {
    private val expectedIdentity: Map<String,Any?> = try {
        val manifest=activity.assets.open("depth-model-manifest.json").bufferedReader().use {org.json.JSONObject(it.readText())}
        val spec=manifest.getJSONObject("models").getJSONObject("android/app/src/main/assets/midas_small.onnx")
        mapOf("model_id" to "android/app/src/main/assets/midas_small.onnx","expected_sha256" to spec.getString("sha256"),
            "calibration_status" to spec.getString("calibration_compatibility"),"integrity" to "NOT_CHECKED_BY_CAPTURE")
    } catch(_: Exception) {mapOf("integrity" to "UNAVAILABLE","calibration_status" to "UNVERIFIED")}
    val store=PhysicalSession(java.io.File(activity.noBackupFilesDir,"physical-benchmark"),mapOf(
        "kind" to if(android.os.Build.FINGERPRINT.contains("generic") || android.os.Build.MODEL.contains("sdk")) "EMULATOR" else "PHYSICAL_PHONE",
        "model" to android.os.Build.MODEL,"manufacturer" to android.os.Build.MANUFACTURER,"sdk" to android.os.Build.VERSION.SDK_INT))
    data class Request(val id: String,val hint: Map<String,Any>,val epoch: Long)
    data class Frame(val request: Request,val bitmap: Bitmap,val key: Long,val metadata: MutableMap<String,Any?>,val done: AtomicBoolean=AtomicBoolean())
    private val request=AtomicReference<Request?>()
    @Volatile private var active=true
    private val status=TextView(activity)
    private val scene=EditText(activity).apply {hint="Scene ID (room/setup group)";setText("pilot-room-1")}
    private val geometry=EditText(activity).apply {hint="Geometry/setup ID";setText("tripod-setup-1")}
    private val distance=EditText(activity).apply {hint="Measured reference cm (hint only)";inputType=8194;setText("40")}
    private val exportExecutor=java.util.concurrent.Executors.newSingleThreadExecutor()
    init {
        val panel=LinearLayout(activity).apply {orientation=LinearLayout.VERTICAL;setPadding(10,4,10,4);setBackgroundColor(0xEE111827.toInt())}
        status.setTextColor(android.graphics.Color.YELLOW);status.textSize=12f
        listOf(scene,geometry,distance).forEach {it.setTextColor(android.graphics.Color.WHITE);it.setSingleLine(true);it.imeOptions=android.view.inputmethod.EditorInfo.IME_ACTION_DONE}
        listOf(status,scene,geometry,distance).forEach {panel.addView(it)}
        val buttons=LinearLayout(activity)
        buttons.addView(Button(activity).apply {text="CHỤP";setOnClickListener {
            try {
                check(request.get()==null) {"Đang chờ frame"}
                check(active) {"PAUSED"}
                val cm=distance.text.toString().toDouble();require(cm.isFinite() && cm>0 && scene.text.isNotBlank() && geometry.text.isNotBlank())
                val hint=mapOf<String,Any>("scene_id" to scene.text.toString(),"geometry_id" to geometry.text.toString(),"reference_cm" to cm,"lighting" to "UNMEASURED")
                val r=Request(store.reserve(hint),hint,store.epoch());request.set(r);refresh("REQUESTED")
                status.postDelayed({if(request.compareAndSet(r,null)) {store.cancel(r.id,"NO_FRAME_WITHIN_2_SECONDS");refresh("INCOMPLETE: camera timeout")}},2000)
            } catch(e: Exception) {refresh(e.toString())}
        }})
        buttons.addView(Button(activity).apply {text="XUẤT";setOnClickListener {
            exportExecutor.execute {try {
                val file=store.export(java.io.File(activity.cacheDir,"physical-exports"))
                val uri=androidx.core.content.FileProvider.getUriForFile(activity,activity.packageName+".physical",file)
                activity.runOnUiThread {activity.startActivity(android.content.Intent.createChooser(android.content.Intent(android.content.Intent.ACTION_SEND).apply {
                    type="application/zip";putExtra(android.content.Intent.EXTRA_STREAM,uri);addFlags(android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION)
                },"Xuất session theo yêu cầu"));refresh("EXPORTED")}
            } catch(e: Exception) {refresh(e.toString())}}
        }})
        panel.addView(buttons)
        store.onChange={refresh(if(store.error.isEmpty()) "READY" else "INCOMPLETE/WRITE_ERROR")}
        val scroll=ScrollView(activity).apply {addView(panel)}
        activity.addContentView(scroll,android.widget.FrameLayout.LayoutParams((300*activity.resources.displayMetrics.density).toInt(),android.view.ViewGroup.LayoutParams.MATCH_PARENT,Gravity.END or Gravity.TOP))
        refresh("READY · reference is not dense ground truth")
    }
    private fun refresh(message: String) {activity.runOnUiThread {status.text="HE009 ${store.id}\n${store.count()} mẫu · $message ${store.error}"}}
    fun take(image: ImageProxy,key: Long,arrival: Double,elapsed: Long): Frame? {
        if(!active) return null
        store.observeFrame(arrival)
        val r=request.getAndSet(null) ?: return null
        if(!store.claim(r.id,key,r.epoch)) return null
        try {
        val start=System.nanoTime();val bitmap=image.toBitmap()
        val metadata=mutableMapOf<String,Any?>("frame_id" to key,"generation_id" to r.epoch,
            "arrival_utc" to java.time.Instant.now().toString(),"capture_hint" to r.hint,
            "camera_timestamp_s" to image.imageInfo.timestamp/1e9,"camera_clock" to "CAMERAX_IMAGE_TIMESTAMP",
            "camera_source_ns" to image.imageInfo.timestamp,
            "health_monotonic_s" to arrival,"arrival_elapsed_ns" to elapsed,
            "image" to mapOf("size" to listOf(bitmap.width,bitmap.height),"format" to "DELIVERED_RGBA_TO_LOSSLESS_PNG",
                "rotation_degrees" to image.imageInfo.rotationDegrees,"crop_rect" to image.cropRect.let {listOf(it.left,it.top,it.right,it.bottom)},
                "additional_crop_applied" to false,"imageproxy_to_bitmap_crop_semantics" to "CAMERAX_API_DELIVERED_UNVERIFIED_ON_DEVICE",
                "model_transform" to "rotate ImageInfo degrees then bilinear stretch; pixel-center API mapping UNVERIFIED_ON_DEVICE",
                "model_input_size" to listOf(Config.INPUT_WIDTH,Config.INPUT_HEIGHT)),
            "camera" to mapOf("lens" to "BACK_CAMERAX_SELECTED","intrinsics" to null),
            "imu" to (imu()?.physicalSnapshot(image.imageInfo.timestamp/1e9) ?: mapOf("imu_status" to "UNAVAILABLE")),
            "timing_ms" to mutableMapOf("camera_copy" to (System.nanoTime()-start)/1e6))
        @Suppress("UNCHECKED_CAST")
        metadata["image"]=(metadata["image"] as Map<String,Any?>)+mapOf("original_to_model_3x3" to PhysicalSession.modelTransform(bitmap.width,bitmap.height,image.imageInfo.rotationDegrees,Config.INPUT_WIDTH,Config.INPUT_HEIGHT),
            "pixel_mapping_status" to "DECLARED_API_PIXEL_CENTER_UNVERIFIED_ON_DEVICE")
        return Frame(r,bitmap,key,metadata)
        } catch(e: Exception) {
            store.submit(r.id,key,r.epoch) {throw e};refresh("INCOMPLETE: RGB_COPY_FAILED");return null
        }
    }
    fun complete(f: Frame?, result: ResearchDepthFrame?, identity: Map<String,Any?>?, reason: String) {
        if(f==null || !f.done.compareAndSet(false,true)) return
        val accepted=store.submit(f.request.id,f.key,f.request.epoch) {
            try {
                val encodingStart=System.nanoTime()
                val bytes=ByteArrayOutputStream();check(f.bitmap.compress(Bitmap.CompressFormat.PNG,100,bytes))
                @Suppress("UNCHECKED_CAST")
                (f.metadata["timing_ms"] as MutableMap<String,Double>)["capture_encoding"]=(System.nanoTime()-encodingStart)/1e6
                @Suppress("UNCHECKED_CAST")
                (f.metadata["timing_ms"] as MutableMap<String,Double>).putAll(result?.timingsMs ?: emptyMap())
                val files=mutableMapOf("rgb" to bytes.toByteArray())
                f.metadata["model"]=identity ?: (expectedIdentity+mapOf("reason" to reason))
                f.metadata["inference"]=mapOf("status" to if(result==null) "UNAVAILABLE" else "AVAILABLE","backend" to "ANDROID_ORT_RESEARCH","reason" to reason,
                    "latency_ms" to result?.latencyMs,"calibration_status" to (result?.calibration?.name ?: "UNVERIFIED"))
                if(result!=null) files["raw_disparity"]=com.google.gson.Gson().toJson(mapOf("frame_id" to f.key,"generation_id" to f.request.epoch,
                    "width" to result.width,"height" to result.height,"values" to result.rawDisparity.map {if(it.isFinite()) it else null})).toByteArray()
                f.metadata to files
            } finally {f.bitmap.recycle()}
        }
        if(!accepted) f.bitmap.recycle()
        refresh(if(accepted) "WRITING (bấm CHỤP để tiếp tục)" else "DROPPED/PAUSED")
    }
    fun resume() {active=true;refresh("READY")}
    fun pause() {active=false;request.set(null);store.pause();refresh("PAUSED")}
    fun close() {request.set(null);store.close();exportExecutor.shutdown()}
}
