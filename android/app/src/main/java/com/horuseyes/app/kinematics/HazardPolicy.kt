package com.horuseyes.app.kinematics
object HazardPolicy {
 fun classify(distance: Float,closing: Float,type: String="OBSTACLE"): String {
  val metric=distance.isFinite() && distance>0
  val dynamic=closing.isFinite() && closing>=0
  if((metric && distance<=40) || (dynamic && closing<=1)) return "CRITICAL"
  if(type in listOf("DROP_OFF","OVERHEAD","SATURATION")) return "WARNING"
  if((metric && distance<140) || (dynamic && closing<=2.5f)) return "WARNING"
  return if(metric && !closing.isNaN()) "SAFE" else "UNKNOWN"
 }
 fun type(mode: String)=listOf("DROP_OFF","OVERHEAD","SATURATION").firstOrNull { mode.startsWith(it) } ?: "OBSTACLE"
}
