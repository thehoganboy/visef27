package com.horuseyes.app.kinematics
import com.horuseyes.app.Config

object HazardPolicy {
 data class MotionEstimate(val raw: Float=Float.NaN,val filtered: Float=0f,val status: String="UNKNOWN",val reason: String="INSUFFICIENT_HISTORY")
 fun motion(times: List<Double>,distances: List<Float>,previous: Float): MotionEstimate {
  if(times.size<2) return MotionEstimate()
  if(times.any { !it.isFinite() } || distances.any { !it.isFinite() } || times.zipWithNext().any { it.second<=it.first }) return MotionEstimate(reason="INVALID_MEASUREMENT_TIME")
  val ts=times.map { it-times.first() };val tm=ts.average();val dm=distances.map { it.toDouble() }.average()
  val denominator=ts.sumOf { (it-tm)*(it-tm) }
  if(denominator<=1e-9) return MotionEstimate(reason="UNDERDETERMINED_TIME")
  val raw=(-ts.indices.sumOf { (ts[it]-tm)*(distances[it]-dm) }/denominator).toFloat()
  if(!raw.isFinite()) return MotionEstimate(reason="NONFINITE_ESTIMATE")
  if(ts.size<3) return MotionEstimate(raw=raw)
  val net=distances.first()-distances.last();val spread=distances.maxOrNull()!!-distances.minOrNull()!!
  if(spread<Config.MOTION_DISP_THRESHOLD_CM || kotlin.math.abs(net)<Config.MIN_NET_DISPLACEMENT_CM) return MotionEstimate(raw=raw,reason="BELOW_DISPLACEMENT_CONFIRMATION")
  var filtered=if(previous==0f) raw else Config.VELOCITY_SMOOTHING*raw+(1-Config.VELOCITY_SMOOTHING)*previous
  if(!filtered.isFinite()) return MotionEstimate(raw=raw,reason="NONFINITE_ESTIMATE")
  if(kotlin.math.abs(filtered)<Config.VZ_DEADBAND_CM_S) filtered=0f
  val steps=distances.zipWithNext().map { it.first-it.second }
  if(steps.any { it>0 } && steps.any { it<0 }) return MotionEstimate(raw,filtered,reason="DIRECTION_REVERSAL_OR_NOISE")
  if(raw>=Config.VZ_MIN_APPROACH_CM_S && filtered>=Config.VZ_MIN_APPROACH_CM_S && net>=Config.MIN_NET_DISPLACEMENT_CM) return MotionEstimate(raw,filtered,"CLOSING","CONFIRMED_CLOSING_TREND")
  if(raw<=-Config.VZ_MIN_APPROACH_CM_S && filtered<=-Config.VZ_MIN_APPROACH_CM_S && net<=-Config.MIN_NET_DISPLACEMENT_CM) return MotionEstimate(raw,filtered,"NONCLOSING","CONFIRMED_RECEDING_TREND")
  return MotionEstimate(raw,filtered,reason="BELOW_VELOCITY_CONFIRMATION")
 }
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
 fun evidence(o: com.horuseyes.app.vision.Obstacle,time: Double,ttc: Float=Float.NaN,v: Float=Float.NaN,motion: String="UNKNOWN",estimate: MotionEstimate?=null,measurementTime: Double=Double.NaN,measurementBasis: String="CALLER_SUPPLIED_UNVERIFIED"): Map<String,Any?> {
  val metric=o.distCm.isFinite() && o.distCm>0
  val level=classify(o.distCm,ttc,type(o.modeText),motion)
  return linkedMapOf("track_id" to o.id,"frame_timestamp_s" to time,"distance_cm" to o.distCm.takeIf { metric },
   "raw_estimated_closing_velocity_cm_s" to estimate?.raw?.takeIf { it.isFinite() },
   "filtered_closing_velocity_cm_s" to estimate?.filtered,
   "motion_evidence_reason" to (estimate?.reason ?: "INSUFFICIENT_HISTORY"),
   "frame_timestamp_basis" to "HEALTH_MONOTONIC","measurement_timestamp_s" to measurementTime.takeIf { it.isFinite() },
   "measurement_timestamp_basis" to measurementBasis,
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
