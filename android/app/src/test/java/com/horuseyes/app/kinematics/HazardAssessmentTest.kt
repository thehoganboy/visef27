package com.horuseyes.app.kinematics
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Test
class HazardAssessmentTest {
 @Test fun sharedPolicy() {
  val root=javaClass.getResourceAsStream("/he007_hazard_cases.json")!!.bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
  for(row in root.getAsJsonArray("cases")) {
   val c=row.asJsonObject
   val d=if(c["distance_cm"].isJsonNull) Float.NaN else c["distance_cm"].asFloat
   val t=if(c["closing_time_s"].isJsonNull) Float.NaN else if(c["closing_time_s"].asString=="INF") Float.POSITIVE_INFINITY else c["closing_time_s"].asFloat
   assertEquals(c.toString(),c["expected"].asString,HazardPolicy.classify(d,t,c["type"].asString,c["motion_status"].asString))
  }
 }
 @Test fun geometryAndDetectorThroughHealthToPcm() {
  val document=javaClass.getResourceAsStream("/he007_geometry_cases.json")!!.bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
  for(row in document.getAsJsonArray("cases")) {
   val r=row.asJsonObject.getAsJsonObject("input"); val e=row.asJsonObject.getAsJsonObject("expected")
   fun a(k: String)=r.getAsJsonArray(k).map { it.asDouble }.toDoubleArray()
   val ep=if(r["position_error"].isJsonNull) null else a("position_error")
   val ev=if(r["velocity_error"].isJsonNull) null else a("velocity_error")
   val provenance=if(r["provenance"].isJsonNull) null else r["provenance"].asString
   val out=com.horuseyes.app.research.SweptAABB.evaluate(a("body_min"),a("body_max"),a("obstacle_min"),a("obstacle_max"),a("velocity"),r["horizon"].asDouble,ep,ev,provenance)
   assertEquals(e["status"].asString,out.status)
   if(!e["time"].isJsonNull) assertEquals(e["time"].asDouble,out.time!!,1e-9)
  }
  for(kind in listOf("DROP_OFF","OVERHEAD","SATURATION")) {
   val w=80; val h=60; val raw=FloatArray(w*h) { 135f }
   if(kind=="DROP_OFF") for(i in 51*w until raw.size) raw[i]=50f
   else if(kind=="OVERHEAD") for(y in 0..8) for(x in 0..19) raw[y*w+x]=420f
   else raw.fill(1200f)
   val scene=com.horuseyes.app.vision.DepthPostprocessor(w,h).interpret(raw)
   org.junit.Assert.assertTrue(scene.allObstacles.any { HazardPolicy.type(it.modeText)==kind })
   org.junit.Assert.assertTrue(scene.allObstacles.all { HazardPolicy.type(it.modeText)!="OBSTACLE" })
   if(kind=="DROP_OFF") {
    val bad=com.horuseyes.app.vision.Obstacle(99,40,30,android.graphics.Rect(20,15,60,45),0f,Float.NaN,0f,Float.NaN,modeText="OBJECT")
    assertEquals("INFERENCE_ERROR",com.horuseyes.app.vision.VisualEvidence.error(scene.copy(allObstacles=listOf(bad)+scene.allObstacles)))
   }
   org.junit.Assert.assertNull(com.horuseyes.app.vision.VisualEvidence.error(scene))
   var now=1.0; val health=com.horuseyes.app.health.SystemHealth(false) { now }
   val kin=KinematicsEngine().compute(scene,now)
   val decision=com.horuseyes.app.budget.AuditoryBudgetManager().coordinate(scene,kin)
   org.junit.Assert.assertTrue(health.cameraFrame(1,now))
   org.junit.Assert.assertTrue(health.finish(health.begin(1,now)!!,decision))
   org.junit.Assert.assertTrue(health.output().isActive); org.junit.Assert.assertFalse(health.output().sensorFault)
   var peak=0
   val sink=object: com.horuseyes.app.audio.PcmSink {
    override fun write(pcm: ShortArray,offset: Int,samples: Int): Int {
     peak=maxOf(peak,pcm.drop(offset).take(samples).maxOf { kotlin.math.abs(it.toInt()) }); return samples
    }
    override fun discardQueuedPcm() {}
   }
   val pcm=com.horuseyes.app.audio.PcmScheduler(sink); pcm.decision=health.output(); pcm.writeNextBlock()
   org.junit.Assert.assertTrue(peak>300)
   if(kind=="SATURATION") {
    now+=.5; assertEquals("STALE",health.output().hazardEvidence["evidence_status"])
    assertEquals("CRITICAL",health.output().threatLevel); now+=.11
   } else now+=.61
   org.junit.Assert.assertFalse(health.output().isActive)
   org.junit.Assert.assertNotNull(decision.hazardEvidence["hazard_type"])
   println("[HE007_EVIDENCE] "+com.google.gson.GsonBuilder().serializeNulls().create().toJson(decision.hazardEvidence))
  }
  assertEquals("SATURATION",HazardPolicy.type("CRITICAL_SATURATED"))
  assertEquals("CRITICAL",HazardPolicy.classify(com.horuseyes.app.Config.DIST_CRITICAL_CM,Float.NaN))
  assertEquals("UNKNOWN",HazardPolicy.classify(260f,Float.POSITIVE_INFINITY))
 }

 @Test fun sharedMotionAndConfig() {
  val root=javaClass.getResourceAsStream("/he007_motion_cases.json")!!.bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
  for(sequence in root.getAsJsonArray("sequences")) {
   val engine=KinematicsEngine()
   for(frame in sequence.asJsonObject.getAsJsonArray("frames")) {
    val f=frame.asJsonObject; val z=f["distance_cm"].asFloat;val x=f["x"].asInt;val at=f["time_s"].asDouble
    val pan=f.get("pan")?.asFloat ?: 0f
    val o=com.horuseyes.app.vision.Obstacle(1,x,100,android.graphics.Rect(x-25,75,x+25,125),pan,z,.6f,Float.NaN,modeText="OBJECT")
    val scene=com.horuseyes.app.vision.DepthResult(floatArrayOf(135f),800,480,z,pan,.6f,Float.NaN,false,mapOf("LEFT" to 350f,"CENTER" to 350f,"RIGHT" to 350f),listOf(o))
    val measurement=if(f.get("measurement_time_s")?.isJsonNull==true) Double.NaN else f.get("measurement_time_s")?.asDouble ?: at
    val kin=engine.compute(scene,at,f["observable"].asBoolean,measurement,f.get("measurement_basis")?.asString ?: "SHARED_FIXTURE_SOURCE_TIME"); val e=kin.hazardEvidence.values.first()
    assertEquals(sequence.asJsonObject["id"].asString,f["motion"].asString,e["motion_status"])
    assertEquals(at,e["frame_timestamp_s"] as Double,1e-9)
    if(measurement.isFinite()) assertEquals(measurement,e["measurement_timestamp_s"] as Double,1e-9) else org.junit.Assert.assertNull(e["measurement_timestamp_s"])
    for((key,actual) in listOf("raw_expected" to "raw_estimated_closing_velocity_cm_s","filtered_expected" to "filtered_closing_velocity_cm_s","ttc_expected" to "closing_time_s")) {
     if(f.has(key) && !f[key].isJsonNull) assertEquals(sequence.asJsonObject["id"].asString,f[key].asDouble,(e[actual] as Number).toDouble(),.001)
    }
    if(f["motion"].asString=="UNKNOWN") org.junit.Assert.assertNull(e["relative_closing_velocity_cm_s"])
    val expected=f["expected"].asString
    assertEquals(if(expected=="SAFE") "NO_HAZARD_OBSERVED" else expected,e["physical_level"])
    if(sequence.asJsonObject["id"].asString=="separate_source_and_health_clocks" && f["motion"].asString=="CLOSING") {
     val h=com.horuseyes.app.health.SystemHealth(false) { at }
     h.cameraFrame(1,at)
     val selected=com.horuseyes.app.budget.AuditoryBudgetManager().coordinate(scene,kin)
     org.junit.Assert.assertTrue(h.finish(h.begin(1,at)!!,selected))
     assertEquals("CRITICAL",h.output().threatLevel); assertEquals(at,h.output().hazardEvidence["frame_timestamp_s"] as Double,1e-9)
    }
    org.junit.Assert.assertSame(kin,engine.compute(scene,at))
   }
  }
  assertEquals("CRITICAL",HazardPolicy.classify(com.horuseyes.app.Config.DIST_CRITICAL_CM,Float.NaN))
  assertEquals("UNKNOWN",HazardPolicy.classify(com.horuseyes.app.Config.DIST_WARNING_CM,Float.NaN))
  assertEquals("CRITICAL",HazardPolicy.classify(300f,com.horuseyes.app.Config.TTC_CRITICAL))
  assertEquals("WARNING",HazardPolicy.classify(300f,com.horuseyes.app.Config.TTC_WARNING))
  val unknownPan=com.horuseyes.app.vision.Obstacle(8,40,30,android.graphics.Rect(20,15,60,45),Float.NaN,35f,1f,Float.NaN,modeText="OBJECT")
  val record=HazardPolicy.evidence(unknownPan,1.0)
  org.junit.Assert.assertNull((record["position_extent"] as Map<*,*>)["pan"])
  com.google.gson.GsonBuilder().serializeNulls().create().toJson(record)
 }

}
