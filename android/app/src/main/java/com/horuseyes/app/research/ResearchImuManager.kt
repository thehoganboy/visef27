package com.horuseyes.app.research

import android.content.Context
import android.hardware.*
import android.hardware.camera2.CameraCharacteristics
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import androidx.camera.camera2.interop.Camera2CameraInfo
import androidx.camera.core.CameraInfo
import androidx.camera.core.ImageProxy
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/** Explicit debug-only acquisition/capture. No geometry result is routed to production. */
internal class ResearchImuManager(private val context: Context,captureOnce: Boolean): SensorEventListener {
    val buffer=ImuBuffer(com.horuseyes.app.Config.RESEARCH_IMU_CAPACITY,com.horuseyes.app.Config.RESEARCH_IMU_INTERVAL_SEC*com.horuseyes.app.Config.RESEARCH_IMU_FRESHNESS_INTERVALS)
    private val sensors=context.getSystemService(Context.SENSOR_SERVICE) as SensorManager
    private val thread=HandlerThread("HE006.IMU").apply { start() }
    private val handler=Handler(thread.looper)
    private val writer=Executors.newSingleThreadExecutor()
    private val capture=AtomicBoolean(captureOnce)
    @Volatile private var active=false
    @Volatile private var startNs=0L
    @Volatile var status="UNAVAILABLE"; private set
    @Volatile private var realtime=false
    @Volatile private var cameraMetadata="{}"
    @Volatile private var sensorMetadata="{}"
    private var angular: Pair<Double,DoubleArray>?=null
    private var acceleration: Pair<Double,DoubleArray>?=null
    private var lease=0L
    private val sessionId=java.util.UUID.randomUUID().toString()
    @Volatile private var accuracyCode=SensorManager.SENSOR_STATUS_UNRELIABLE
    @Synchronized fun start() {
        if(active) return
        val rotation=sensors.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR) ?: run { status="MISSING_ROTATION_VECTOR"; return }
        sensorMetadata=JSONObject().put("name",rotation.name).put("vendor",rotation.vendor).put("version",rotation.version).put("type",rotation.type).toString()
        startNs=SystemClock.elapsedRealtimeNanos(); active=true; lease=buffer.start()
        val period=(com.horuseyes.app.Config.RESEARCH_IMU_INTERVAL_SEC*1e6).toInt()
        if(!sensors.registerListener(this,rotation,period,handler)) { stop(); status="REGISTRATION_FAILED"; return }
        for(type in listOf(Sensor.TYPE_GYROSCOPE,Sensor.TYPE_LINEAR_ACCELERATION,Sensor.TYPE_GRAVITY))
            sensors.getDefaultSensor(type)?.let { sensors.registerListener(this,it,period,handler) }
        status="OS_FUSED_UNVALIDATED"
    }
    @Synchronized fun stop() {
        active=false; sensors.unregisterListener(this); buffer.stop(); angular=null; acceleration=null; status="PAUSED"
    }
    fun close() { stop(); thread.quitSafely(); writer.shutdown() }
    private fun resetSensor(reason: String) {
        buffer.stop(); angular=null; acceleration=null; status=reason
    }
    override fun onAccuracyChanged(sensor: Sensor?,accuracy: Int) { /* Per-event accuracy retained below. */ }
    @Synchronized override fun onSensorChanged(event: SensorEvent) {
        if(!active || event.timestamp<startNs) return
        val time=event.timestamp/1e9
        val values=event.values.map { it.toDouble() }.toDoubleArray()
        if(values.any { !it.isFinite() }) { resetSensor("INVALID_SENSOR"); return }
        when(event.sensor.type) {
            Sensor.TYPE_GYROSCOPE -> angular=time to values.copyOf()
            Sensor.TYPE_LINEAR_ACCELERATION -> acceleration=time to values.copyOf()
            Sensor.TYPE_ROTATION_VECTOR -> {
                accuracyCode=event.accuracy
                if(event.accuracy<=SensorManager.SENSOR_STATUS_UNRELIABLE) { resetSensor("SENSOR_UNRELIABLE"); return }
                val q=FloatArray(4); val matrix=FloatArray(9)
                try {
                    SensorManager.getQuaternionFromVector(q,event.values)
                    SensorManager.getRotationMatrixFromVector(matrix,event.values)
                    // Rotation-vector matrix maps device to ENU. Physical down in device is -row 3.
                    val gravity=doubleArrayOf(-matrix[6]*9.80665,-matrix[7]*9.80665,-matrix[8]*9.80665)
                    lease=buffer.start()
                    fun fresh(pair: Pair<Double,DoubleArray>?)=pair?.takeIf { time>=it.first && time-it.first<=buffer.maxAge }
                    val gy=fresh(angular); val acc=fresh(acceleration)
                    val accepted=buffer.append(ImuSample(time,q.map { it.toDouble() }.toDoubleArray(),gravity,gy?.second?.copyOf(),acc?.second?.copyOf(),
                        "ANDROID_ROTATION_VECTOR", "ANDROID_ELAPSED_REALTIME", "OS_FUSED_UNVALIDATED",null,gy?.first,acc?.first),lease)
                    if(!accepted) { angular=null; acceleration=null }
                    status=if(accepted) "OS_FUSED_UNVALIDATED" else "SENSOR_SAMPLE_REJECTED"
                } catch (_: Exception) { resetSensor("INVALID_SENSOR") }
            }
        }
    }
    @androidx.annotation.OptIn(androidx.camera.camera2.interop.ExperimentalCamera2Interop::class)
    @Synchronized fun configureCamera(info: CameraInfo) {
        try {
            val c=Camera2CameraInfo.from(info)
            realtime=c.getCameraCharacteristic(CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE)==CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE_REALTIME
            val k=c.getCameraCharacteristic(CameraCharacteristics.LENS_INTRINSIC_CALIBRATION)
            cameraMetadata=JSONObject().put("timestamp_source",if(realtime) "API_REALTIME_DECLARED" else "UNKNOWN")
                .put("camera_id",c.cameraId).put("sensor_orientation_degrees",c.getCameraCharacteristic(CameraCharacteristics.SENSOR_ORIENTATION) ?: JSONObject.NULL)
                .put("sensor_intrinsics_unmapped",k?.let { JSONArray(it.toList()) } ?: JSONObject.NULL)
                .put("intrinsics_provenance","Camera2 sensor calibration; ImageProxy crop/rotate mapping UNVERIFIED")
                .put("camera_to_device",JSONObject.NULL).put("transform_version",JSONObject.NULL).toString()
        } catch (_: Exception) { realtime=false; cameraMetadata="{}" }
    }
    @Synchronized fun frame(image: ImageProxy,key: Long,healthArrival: Double,arrivalElapsed: Long) {
        if(!active && status=="PAUSED") return
        val source=image.imageInfo.timestamp/1e9
        // API clock compatibility is distinct from a measured timing-error bound (unknown -> UNSYNCED).
        if(!capture.compareAndSet(true,false)) return
        // Same manager lifecycle section and same buffer epoch for all IMU fields.
        // Later stop/reset does not mutate this historical, immutable capture.
        val frozen=buffer.capture(source,"ANDROID_ELAPSED_REALTIME",realtime,null)
        val aligned=frozen.alignment; val trace=frozen.samples
        val metadata=cameraMetadata; val accuracy=accuracyCode; val imuStatus=status; val sensor=sensorMetadata
        val rgb=image.toBitmap() // opt-in one-frame copy; all encoding/file I/O stays off camera thread
        val rotation=image.imageInfo.rotationDegrees; val timestamp=image.imageInfo.timestamp
        val crop=image.cropRect.let { listOf(it.left,it.top,it.right,it.bottom) }
        try { writer.execute {
            try {
                val directory=File(context.noBackupFilesDir,"inertial-research/$sessionId").apply { mkdirs() }
                File(directory,"rgb.png").outputStream().use { rgb.compress(android.graphics.Bitmap.CompressFormat.PNG,100,it) }
                fun array(v: DoubleArray?)=v?.let { JSONArray(it.toList()) } ?: JSONObject.NULL
                val samples=JSONArray(trace.map { s -> JSONObject().put("timestamp_s",s.time).put("quaternion_wxyz",array(s.q))
                    .put("gravity_down_m_s2",array(s.gravity)).put("angular_velocity_rad_s",array(s.angular))
                    .put("linear_acceleration_m_s2",array(s.acceleration)).put("source",s.source).put("timebase",s.timebase)
                    .put("angular_velocity_timestamp_s",s.angularTime ?: JSONObject.NULL).put("linear_acceleration_timestamp_s",s.accelerationTime ?: JSONObject.NULL)
                    .put("generation",frozen.generation).put("quality",s.quality).put("timestamp_uncertainty_s",s.timingUncertainty ?: JSONObject.NULL) })
                val packet=JSONObject().put("schema",1).put("data_kind","NATIVE_SENSOR_CAPTURE_UNVALIDATED")
                    .put("frame_id",key).put("camera_source_ns",timestamp).put("camera_arrival_elapsed_ns",arrivalElapsed)
                    .put("health_arrival_s",healthArrival).put("imu_alignment",aligned.status).put("imu_samples",samples)
                    .put("session_id",sessionId).put("imu_generation",aligned.generation).put("generation",frozen.generation)
                    .put("sample_generation",frozen.generation).put("capture_consistency","ATOMIC_IMU_EPOCH")
                    .put("imu_coordinate_frame","DEVICE").put("world_reference","ANDROID_ENU_Z_UP")
                    .put("imu_status",imuStatus).put("sensor_accuracy_code",accuracy)
                    .put("sensor_identity",JSONObject(sensor)).put("device",JSONObject().put("model",android.os.Build.MODEL).put("sdk",android.os.Build.VERSION.SDK_INT))
                    .put("sensor_availability",JSONObject().put("rotation_vector",sensors.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)!=null)
                        .put("gyroscope",sensors.getDefaultSensor(Sensor.TYPE_GYROSCOPE)!=null).put("linear_acceleration",sensors.getDefaultSensor(Sensor.TYPE_LINEAR_ACCELERATION)!=null)
                        .put("gravity",sensors.getDefaultSensor(Sensor.TYPE_GRAVITY)!=null))
                    .put("camera",JSONObject(metadata)).put("rgb","rgb.png").put("width",rgb.width).put("height",rgb.height)
                    .put("rotation_degrees",rotation).put("camera_height_m",JSONObject.NULL).put("height_bound_m",JSONObject.NULL)
                    .put("crop_rect",JSONArray(crop)).put("pixel_mapping_status","UNVERIFIED_RAW_IMAGEPROXY")
                    .put("ground_contact_reference",JSONObject.NULL).put("measured_distance_m",JSONObject.NULL)
                    .put("calibration_status","UNVERIFIED").put("geometry_status","UNAVAILABLE")
                    .put("requested_imu_interval_s",com.horuseyes.app.Config.RESEARCH_IMU_INTERVAL_SEC).put("freshness_max_age_s",buffer.maxAge)
                val file=android.util.AtomicFile(File(directory,"capture.json")); val stream=file.startWrite()
                try { stream.write(packet.toString().toByteArray()); file.finishWrite(stream) } catch(e: Exception) { file.failWrite(stream); throw e }
            } catch(e: Exception) { android.util.Log.e("HE006","Explicit capture failed",e) }
            finally { rgb.recycle() }
        } } catch (_: java.util.concurrent.RejectedExecutionException) { rgb.recycle() }
    }

    /** Atomic HE-006 epoch snapshot; no encoding, image retention or file I/O. */
    @Synchronized fun physicalSnapshot(source: Double): Map<String,Any?> {
        val frozen=buffer.capture(source,"ANDROID_ELAPSED_REALTIME",realtime,null)
        return mapOf("capture_consistency" to "ATOMIC_IMU_EPOCH","generation" to frozen.generation,
            "imu_generation" to frozen.generation,"sample_generation" to frozen.generation,
            "imu_alignment" to frozen.alignment.status,"imu_status" to status,
            "camera" to com.google.gson.Gson().fromJson(cameraMetadata,Map::class.java),
            "world_reference" to "ANDROID_ENU_Z_UP","timestamp_uncertainty_s" to null,
            "imu_samples" to frozen.samples.map {s->mapOf("timestamp_s" to s.time,"quaternion_wxyz" to s.q.toList(),
                "gravity_down_m_s2" to s.gravity.toList(),"angular_velocity_rad_s" to s.angular?.toList(),
                "source" to s.source,"linear_acceleration_m_s2" to s.acceleration?.toList(),
                "angular_velocity_timestamp_s" to s.angularTime,"linear_acceleration_timestamp_s" to s.accelerationTime,
                "timestamp_uncertainty_s" to s.timingUncertainty,
                "generation" to frozen.generation,"timebase" to s.timebase,"quality" to s.quality)})
    }
}
