package com.horuseyes.app.kinematics
import com.horuseyes.app.Config

object HazardPolicy {
 fun classify(distance: Float,closing: Float,type: String="OBSTACLE",motion: String="UNKNOWN"): String {
  val metric=distance.isFinite() && distance>0
  val dynamic=closing.isFinite() && closing>=0
  if((metric && distance<=Config.DIST_CRITICAL_CM) || (dynamic && closing<=Config.TTC_CRITICAL)) return "CRITICAL"
  if(type=="SATURATION") return "CRITICAL"
  if(type in listOf("DROP_OFF","OVERHEAD","SATURATION")) return "WARNING"
  if((metric && distance<Config.DIST_WARNING_CM) || (dynamic && closing<=Config.TTC_WARNING)) return "WARNING"
  return if(metric && ((motion=="NONCLOSING" && closing==Float.POSITIVE_INFINITY) || (motion=="CLOSING" && dynamic))) "SAFE" else "UNKNOWN"
 }
 fun type(mode: String)=if(mode.startsWith("CRITICAL_SATURATED")) "SATURATION" else listOf("DROP_OFF","OVERHEAD","SATURATION").firstOrNull { mode.startsWith(it) } ?: "OBSTACLE"
 fun nonmetric(scene: com.horuseyes.app.vision.DepthResult)=scene.distCm.isNaN() && scene.allObstacles.firstOrNull()?.let { it.distCm.isNaN() && type(it.modeText)!="OBSTACLE" } == true
 fun evidence(o: com.horuseyes.app.vision.Obstacle,time: Double,ttc: Float=Float.NaN,v: Float=Float.NaN,motion: String="UNKNOWN"): Map<String,Any?> {
  val metric=o.distCm.isFinite() && o.distCm>0
  val level=classify(o.distCm,ttc,type(o.modeText),motion)
  return linkedMapOf("track_id" to o.id,"frame_timestamp_s" to time,"distance_cm" to o.distCm.takeIf { metric },
   "measurement_basis" to if(metric) "METRIC_ESTIMATED_UNVERIFIED" else "NONMETRIC_CUE",
   "relative_closing_velocity_cm_s" to v.takeIf { it.isFinite() && motion!="UNKNOWN" },"motion_status" to motion,
   "closing_time_s" to ttc.takeIf { it.isFinite() && it>=0 },"closing_status" to if(ttc.isFinite() && ttc>=0) "CLOSING" else if(motion=="NONCLOSING" && ttc==Float.POSITIVE_INFINITY) "NONCLOSING" else "UNKNOWN",
   "geometric_collision_time_s" to null,"geometry_applicability" to "UNVERIFIED",
   "position_extent" to mapOf("image_bbox_xywh" to listOf(o.bbox.left,o.bbox.top,o.bbox.width(),o.bbox.height()),"pan" to o.pan.takeIf { it.isFinite() }),
   "path_overlap" to "UNKNOWN","hazard_type" to type(o.modeText),"numerical_validity" to if(metric) "VALID" else if(type(o.modeText)!="OBSTACLE") "NONMETRIC" else "INVALID",
   "visual_observability" to "OBSERVABLE","calibration_trust" to "UNVERIFIED","motion_uncertainty" to "UNKNOWN",
   "uncertainty_provenance" to "NOT_QUANTIFIED","physical_level" to if(level=="SAFE") "NO_HAZARD_OBSERVED" else level,
   "reason_codes" to listOf(if(type(o.modeText)!="OBSTACLE") "SPECIAL_"+type(o.modeText) else "LEGACY_DISTANCE_OR_CLOSING_POLICY"),"evidence_status" to "UNVERIFIED")
 }
}
