package com.horuseyes.app.budget
import android.graphics.Rect
import com.google.gson.*
import com.horuseyes.app.audio.*
import com.horuseyes.app.health.SystemHealth
import com.horuseyes.app.kinematics.*
import com.horuseyes.app.vision.*
import org.junit.Test
import org.junit.Assert.*
import kotlin.math.*

/** Offline native production-PCM replay. All logging happens after each render owner stops. */
class HE008ReplayTest {
    private fun percentiles(v: List<Double>): Map<String,Any?> {
        val s=v.sorted()
        fun p(q: Double): Double? { if(s.isEmpty()) return null;val at=q*(s.size-1);val i=at.toInt();return s[i]+(s[min(i+1,s.lastIndex)]-s[i])*(at-i) }
        return mapOf("count" to s.size,"p50" to p(.5),"p95" to p(.95),"p99" to p(.99),"max" to s.lastOrNull())
    }
    private fun number(v: JsonElement?): Float=if(v==null || v.isJsonNull) Float.NaN else if(v.asString=="INF") Float.POSITIVE_INFINITY else v.asFloat
    @Test fun nativeReplayAblations() {
        if(System.getenv("HE008_RUN_REPLAY")!="1") { println("[HE008_REPLAY] NOT_RUN: set HE008_RUN_REPLAY=1 for the offline native benchmark");return }
        val doc=javaClass.getResourceAsStream("/he008_replay_traces.json")!!.bufferedReader().use {JsonParser.parseReader(it).asJsonObject}
        val violations=mutableListOf<String>()
        for(caseValue in doc.getAsJsonArray("cases")) for(variant in listOf("A0","A1","A2","A3")) {
            val c=caseValue.asJsonObject;val frames=c.getAsJsonArray("frames");var now=0.0
            val health=SystemHealth(false) {now}
            var modernBudget=AuditoryBudgetManager(variant=="A1" || variant=="A3");var oldBudget=LegacyHE008Budget()
            var generation: Long?=null;var index=0;var key=0L
            var baselineMeasure=WarningCadence(44100)
            val scheduleRows=mutableListOf<Map<String,Any?>>()
            var lastPcmOnset: Double?=null
            var category=0;var sampleCursor=0L;var observedFrames=0L;val occupied=LongArray(4);val alerts=LongArray(3)
            val lastSignal=LongArray(3) {-1000000000};var silent=0L;var maxSilent=0L
            var firstDesired: Long?=null;var firstPcm: Long?=null;var previousTarget=0;var switches=0
            var priorCritical=0;var awaiting: Long?=null;var missed=0;var episodes=0
            val response=mutableListOf<Double>();val renderTimes=mutableListOf<Double>();val decisionTimes=mutableListOf<Double>()
            val thresholds=doubleArrayOf(1e-5,1e-4,1e-3)
            val sensitivity=LongArray(3)
            var clipped=0L;var partialWrites=0;var blockWrites=0
            val sink=object: PcmSink {
                override fun discardQueuedPcm() {}
                override fun write(pcm: ShortArray,offset: Int,samples: Int): Int {
                    val n=if(c["id"].asString=="backpressure") min(118,samples) else samples
                    if(n<samples) partialWrites++
                    for(i in offset until offset+n) if(i%2==1) {
                        val magnitude=max(abs(pcm[i-1].toInt()),abs(pcm[i].toInt()))/32767.0
                        if(abs(pcm[i-1].toInt())/32767.0>=.999) clipped++
                        if(abs(pcm[i].toInt())/32767.0>=.999) clipped++
                        for(j in 0..2) if(magnitude>thresholds[j]) sensitivity[j]++
                        if(magnitude>1e-4) {
                            occupied[3]++
                            if(category!=0) {
                                val slot=if(category==1) 0 else if(category==2) 1 else 2
                                occupied[slot]++
                                if(observedFrames-lastSignal[slot]>441) { alerts[slot]++;lastPcmOnset=sampleCursor/44100.0 }
                                lastSignal[slot]=observedFrames
                            }
                            if(category in 1..2 && firstPcm==null) firstPcm=sampleCursor
                            if(category==2 && awaiting!=null) { response.add((sampleCursor-awaiting!!)*1000.0/44100);awaiting=null }
                        }
                        if(category==1 && magnitude<=1e-4) {silent++;maxSilent=max(maxSilent,silent)} else silent=0
                        if(variant=="A0") baselineMeasure.observe(pcm[i-1]/32767.0,pcm[i]/32767.0,category)
                        sampleCursor++;observedFrames++
                    }
                    blockWrites+=n;return n
                }
            }
            var modern=PcmScheduler(sink,java.util.Random(8008),variant=="A2" || variant=="A3",clock={now})
            var legacy=LegacyHE008Pcm(sink,java.util.Random(8008))
            val restarted=mutableSetOf<Double>()
            fun within(field: String): Boolean=c.getAsJsonArray(field)?.any {now>=it.asJsonArray[0].asDouble && now<it.asJsonArray[1].asDouble} ?: false
            val blocks=(c["duration_s"].asDouble*100).toInt()
            for(block in 0 until blocks) {
                now=block/100.0;sampleCursor=block*441L
                health.setPaused(within("pause"));health.setMuted(within("mute"))
                for(at in c.getAsJsonArray("restart")) if(now>=at.asDouble && restarted.add(at.asDouble)) {
                    health.setPaused(true);health.setPaused(false);generation=null;baselineMeasure=WarningCadence(44100)
                    modern=PcmScheduler(sink,java.util.Random(8008),variant=="A2" || variant=="A3",clock={now});legacy=LegacyHE008Pcm(sink,java.util.Random(8008))
                }
                while(index<frames.size() && frames[index].asJsonObject["at"].asDouble<=now+1e-9) {
                    val f=frames[index++].asJsonObject;key++
                    if(!health.cameraFrame(key,f["at"].asDouble,f["visible"].asBoolean)) continue
                    val ticket=health.begin(key,f["at"].asDouble) ?: continue
                    if(generation!=ticket.generation) { modernBudget=AuditoryBudgetManager(variant=="A1" || variant=="A3");oldBudget=LegacyHE008Budget();generation=ticket.generation }
                    val observations=mutableListOf<Obstacle>();val ttcs=mutableMapOf<Int,Float>();val threats=mutableMapOf<Int,String>();val evidence=mutableMapOf<Int,Map<String,Any?>>()
                    for(raw in f.getAsJsonArray("candidates")) {
                        val q=raw.asJsonObject;val id=q["id"].asInt;val z=number(q["distance_cm"]);val t=number(q["ttc_s"])
                        val o=Obstacle(id,80+id*100,100,Rect(50,75,100,125),number(q["pan"]),z,number(q["proximity"]),q.get("uncertainty")?.asFloat ?: .1f,modeText=q["mode"].asString)
                        observations.add(o);ttcs[id]=t;threats[id]=HazardPolicy.classify(z,t,HazardPolicy.type(o.modeText),q["motion"].asString)
                        val e=HazardPolicy.evidence(o,f["at"].asDouble,t,0f,q["motion"].asString).toMutableMap()
                        if(q["verified"].asBoolean) {e["calibration_trust"]="VERIFIED";e["evidence_status"]="CURRENT";e["motion_uncertainty"]="VERIFIED_BOUNDED";e["uncertainty_provenance"]="STIPULATED_SYNTHETIC_REFERENCE_ONLY"}
                        evidence[id]=e
                    }
                    val scene=DepthResult(floatArrayOf(135f),640,480,observations.firstOrNull()?.distCm ?: 250f,0f,.6f,.1f,false,mapOf("LEFT" to 250f,"CENTER" to 250f,"RIGHT" to 250f),observations)
                    val kin=KinematicsResult(Float.POSITIVE_INFINITY,0f,emptyMap(),"NONE",false,"UNKNOWN",ttcs,emptyMap(),emptyMap(),frameTimestamp=f["at"].asDouble,obstacleThreats=threats,hazardEvidence=evidence)
                    val start=System.nanoTime();val decision=if(variant=="A0") oldBudget.coordinate(scene,kin) else modernBudget.coordinate(scene,kin)
                    decisionTimes.add((System.nanoTime()-start)/1e6);health.finish(ticket,decision)
                }
                val d=health.output()
                category=if(d.isActive && d.threatLevel=="CRITICAL") 2 else if(d.sensorFault) 4 else if(d.isActive) 1 else 0
                val id=if(d.isActive) d.activeObstacleId else 0
                if(id!=0 && previousTarget!=0 && id!=previousTarget) switches++
                if(id!=0) previousTarget=id
                if(category in 1..2 && firstDesired==null) firstDesired=sampleCursor
                val criticalId=if(category==2) id else 0
                if(criticalId!=0 && criticalId!=priorCritical) { if(awaiting!=null) missed++;awaiting=sampleCursor;episodes++ }
                priorCritical=criticalId
                modern.decision=d;legacy.decision=d
                if(within("stalled_output")) continue
                blockWrites=0;val start=System.nanoTime()
                while(blockWrites<882) { val n=if(variant=="A0") legacy.writeNextBlock() else modern.writeNextBlock();check(n>0) }
                renderTimes.add((System.nanoTime()-start)/1e6)
                if(block%10==0) {
                    val measure=if(variant=="A0") baselineMeasure else modern.cadence
                    val base=if(category==4) .35 else if(category==0) 0.0 else if(variant=="A0") legacy.measuredBaseline.toDouble() else measure.baselineInterval
                    scheduleRows.add(linkedMapOf("platform" to "Kotlin/JVM","case" to c["id"].asString,"variant" to variant,
                        "monotonic_timestamp_s" to now,"pcm_time_s" to measure.frames/44100.0,"track_id" to id,"selected_hazard" to id,
                        "physical_threat" to d.threatLevel,"evidence_status" to d.evidenceState,"baseline_interval_s" to base,
                        "scheduled_interval_s" to if(variant=="A0") base else measure.scheduledInterval,
                        "occupancy" to listOf("warning","critical","fault","total").mapIndexed { i,label -> label to measure.counts[i].toDouble()/measure.windowFrames }.toMap(),
                        "scheduling_reason" to if(variant=="A0") "LEGACY_BASELINE" else measure.reason,
                        "safety_override_reason" to if(variant=="A0") (if(category==2) "CRITICAL" else if(category==4) "FAULT" else "NONE") else measure.safetyOverride,
                        "alert_onset_s" to firstDesired?.let { it/44100.0 },"pcm_onset_s" to firstPcm?.let { it/44100.0 },"last_pcm_pulse_onset_s" to lastPcmOnset,"audio_generation" to restarted.size))
                }
            }
            if(awaiting!=null) missed++
            if(missed>0 || maxSilent/44100.0>2.0 || response.any { it>10.0 }) violations.add("${c["id"]} $variant missed=$missed silence=${maxSilent/44100.0} response=$response")
            val result=linkedMapOf<String,Any?>("platform" to "Kotlin/JVM","case" to c["id"].asString,"split" to c["split"].asString,"variant" to variant,
                "pcm_observed_coverage" to observedFrames.toDouble()/(blocks*441),"unproduced_pcm_s" to (blocks*441-observedFrames)/44100.0,
                "occupancy_denominator" to "observed production PCM frames; unproduced output unavailable",
                "occupancy_percent" to mapOf("warning" to occupied[0]*100.0/observedFrames,"critical" to occupied[1]*100.0/observedFrames,"fault" to occupied[2]*100.0/observedFrames,"total" to occupied[3]*100.0/observedFrames),
                "sensitivity_occupancy_percent" to thresholds.indices.associate { thresholds[it].toString() to sensitivity[it]*100.0/observedFrames },
                "hazard_alerts_per_minute" to (alerts[0]+alerts[1])*60.0/c["duration_s"].asDouble,"target_switches" to switches,
                "time_to_first_alert_ms" to firstPcm?.let { (it-(firstDesired ?: it))*1000.0/44100 },"critical_preemption_pcm_timeline_ms" to percentiles(response),
                "critical_episodes" to episodes,"missed_critical_scheduler" to missed,"longest_warning_silence_s" to maxSilent/44100.0,
                "clipped_samples" to clipped,"invalid_samples" to 0,"partial_writes" to partialWrites,
                "coordinator_overhead_ms" to percentiles(decisionTimes),"renderer_with_measurement_overhead_ms" to percentiles(renderTimes),
                "conditions" to "Synchronous virtual-time production PCM replay with mock sink; no physical device latency. Android baseline has no earcon implementation.")
            val gson=GsonBuilder().serializeNulls().create()
            for(row in scheduleRows) println("[HE008_SCHEDULE] "+gson.toJson(row))
            println("[HE008_NATIVE] "+GsonBuilder().serializeNulls().create().toJson(result))
        }
        assertTrue(violations.joinToString("; "),violations.isEmpty())
    }
}
