package com.horuseyes.app.research

import com.google.gson.Gson
import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/** Storage owner only. Requests are durable before camera arming; no camera/audio file I/O. */
internal class PhysicalSession(parent: File, private val device: Map<String,Any>,
    private val write: (File,ByteArray)->Unit = {f,b -> f.outputStream().use {it.write(b);it.fd.sync()} }) : AutoCloseable {
    val id=UUID.randomUUID().toString()
    val directory=File(parent,id)
    private val gson=Gson()
    private val rows=linkedMapOf<String,MutableMap<String,Any?>>()
    private val executor=ThreadPoolExecutor(1,1,0,TimeUnit.MILLISECONDS,ArrayBlockingQueue<Runnable>(2))
    private var outstanding=0
    private var arrivals=0L
    private var firstArrival: Double?=null
    private var lastArrival: Double?=null
    private val intervals=java.util.ArrayDeque<Double>()
    private val submitted=mutableSetOf<String>()
    var generation=0L;private set
    @Volatile var error="";private set
    @Volatile var onChange: (() -> Unit)? = null
    init { check(directory.mkdirs()); persist() }
    @Synchronized private fun persist() {
        val bytes=gson.toJson(mapOf("schema_version" to 1,"session_id" to id,"data_kind" to if(device["kind"]=="SYNTHETIC") "SYNTHETIC_CAPTURE" else "NATIVE_CAPTURE_UNANNOTATED","device" to device,"samples" to rows.values.toList(),
            "profile" to mapOf("arrival_count" to arrivals,"first_arrival_s" to firstArrival,"last_arrival_s" to lastArrival,"arrival_intervals_s" to intervals.toList(),"camera_driver_drops" to "NOT_OBSERVABLE_CAMERAX"))).toByteArray()
        val temp=File(directory,"manifest.tmp");write(temp,bytes)
        Files.move(temp.toPath(),File(directory,"manifest.json").toPath(),StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING)
    }
    @Synchronized fun reserve(hint: Map<String,Any>): String {
        check(!executor.isShutdown && outstanding<3);val key=UUID.randomUUID().toString()
        rows[key]=linkedMapOf("sample_id" to key,"status" to "REQUESTED","artifacts" to emptyList<Any>(),"capture_hint" to hint)
        try {persist()} catch(e: Exception) {rows.remove(key);error=e.toString();throw e}
        return key
    }
    @Synchronized fun epoch()=generation
    @Synchronized fun observeFrame(at: Double) {
        if(!at.isFinite() || lastArrival?.let {at<=it}==true) return
        lastArrival?.let {if(intervals.size==4096) intervals.removeFirst();intervals.addLast(at-it)}
        if(firstArrival==null) firstArrival=at
        lastArrival=at;arrivals++
    }
    @Synchronized fun cancel(key: String,reason: String) {
        val row=rows[key] ?: return
        if(row["status"]=="REQUESTED" && row["frame_id"]==null) {row["status"]="INCOMPLETE";row["error"]=reason;try {persist()} catch(e: Exception) {error=e.toString()}}
    }
    @Synchronized fun claim(key: String,frame: Long,epoch: Long): Boolean {
        val row=rows[key] ?: return false
        if(epoch!=generation || row["status"]!="REQUESTED" || row["frame_id"]!=null) return false
        row["frame_id"]=frame;row["generation_id"]=epoch;return true
    }
    @Synchronized fun count()=rows.values.count {it["status"]=="COMPLETE"}
    @Synchronized fun busy()=outstanding>0
    @Synchronized fun pause() {
        generation++
        rows.values.filter {it["status"]=="REQUESTED" && it["frame_id"]==null}.forEach {it["status"]="CANCELLED";it["error"]="PAUSED_BEFORE_FRAME"}
        // Lifecycle thread may persist; no call originates in audio/camera callbacks.
        try {persist()} catch(e: Exception) {error=e.toString()}
    }
    @Synchronized fun submit(key: String,frame: Long,epoch: Long,produce: ()->Pair<Map<String,Any?>,Map<String,ByteArray>>): Boolean {
        val row=rows[key] ?: return false
        if(row["status"]!="REQUESTED" || row["frame_id"]!=frame || row["generation_id"]!=epoch || !submitted.add(key)) return false
        outstanding++
        try {executor.execute {
            val start=System.nanoTime()
            try {
                val (input,files)=produce();val metadata=input.toMutableMap()
                metadata["frame_id"]=frame;metadata["generation_id"]=epoch;metadata["session_id"]=id
                check(files.keys.all {it in setOf("rgb","raw_disparity")})
                val output=files.toMutableMap();output["evidence"]=gson.toJson(metadata).toByteArray()
                val dir=File(directory,key);check(dir.mkdir())
                val artifacts=output.map {(role,bytes)->
                    val name=if(role=="rgb") "rgb.png" else "$role.json";write(File(dir,name),bytes)
                    mapOf("role" to role,"path" to "$key/$name","sha256" to hash(bytes),"bytes" to bytes.size,"frame_id" to frame,"generation_id" to epoch)
                }
                synchronized(this) {row["artifacts"]=artifacts;row["status"]="COMPLETE";row["writer_ms"]=(System.nanoTime()-start)/1e6;persist()}
            } catch(e: Exception) {
                synchronized(this) {row["status"]="INCOMPLETE";row["error"]=e.toString();error=e.toString();try {persist()} catch(_: Exception) {}}
            } finally {synchronized(this) {outstanding--};onChange?.invoke()}
        };return true} catch(e: java.util.concurrent.RejectedExecutionException) {
            outstanding--;row["status"]="DROPPED";row["error"]="WRITER_QUEUE_FULL_OR_STOPPED";error=row["error"].toString();return false
        }
    }
    @Synchronized fun export(parent: File): File {
        check(outstanding==0) {"Wait for writer before export"};persist();check(parent.exists() || parent.mkdirs())
        val file=File(parent,"$id-${UUID.randomUUID()}.zip");check(file.createNewFile())
        ZipOutputStream(file.outputStream()).use {zip -> directory.walkTopDown().filter {it.isFile && it.name!="manifest.tmp"}.forEach {
            zip.putNextEntry(ZipEntry(it.relativeTo(directory).invariantSeparatorsPath));it.inputStream().use {src->src.copyTo(zip)};zip.closeEntry()
        }}
        return file
    }
    override fun close() {pause();executor.shutdown()}
    companion object {
        fun hash(bytes: ByteArray)=MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") {"%02x".format(it)}
        fun modelTransform(w: Int,h: Int,rotation: Int,ow: Int,oh: Int): List<Double> {
            val r=when(rotation) {
                0 -> listOf(1.0,0.0,0.0,0.0,1.0,0.0)
                90 -> listOf(0.0,-1.0,h-1.0,1.0,0.0,0.0)
                180 -> listOf(-1.0,0.0,w-1.0,0.0,-1.0,h-1.0)
                270 -> listOf(0.0,1.0,0.0,-1.0,0.0,w-1.0)
                else -> error("Invalid camera rotation")
            }
            val sx=ow.toDouble()/(if(rotation%180==0) w else h)
            val sy=oh.toDouble()/(if(rotation%180==0) h else w)
            return listOf(sx*r[0],sx*r[1],sx*r[2]+(sx-1)/2,sy*r[3],sy*r[4],sy*r[5]+(sy-1)/2,0.0,0.0,1.0)
        }
    }
}
