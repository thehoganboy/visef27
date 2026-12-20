package com.horuseyes.app.research
import kotlin.math.*
data class SweptResult(val status: String,val time: Double?,val researchOnly: Boolean=true)
object SweptAABB {
 fun evaluate(lower: DoubleArray,upper: DoubleArray,a: DoubleArray,b: DoubleArray,v: DoubleArray,horizon: Double,ep: DoubleArray?,ev: DoubleArray?,provenance: String?): SweptResult {
  val unavailable=SweptResult("UNAVAILABLE",null)
  if(ep==null || ev==null || provenance.isNullOrEmpty() || !horizon.isFinite() || horizon<=0) return unavailable
  if(listOf(lower,upper,a,b,v,ep,ev).any { it.size!=3 || it.any { x -> !x.isFinite() } } || ep.any { it<0 } || ev.any { it<0 }) return unavailable
  var entry=0.0; var exit=horizon
  for(i in 0..2) {
   if(lower[i]>upper[i] || a[i]>b[i]) return unavailable
   val error=ep[i]+ev[i]*horizon; val lo=a[i]-error; val hi=b[i]+error
   if(!error.isFinite() || !lo.isFinite() || !hi.isFinite()) return unavailable
   if(v[i]==0.0) { if(hi<lower[i] || lo>upper[i]) return SweptResult("NO_INTERSECTION_UNDER_ASSUMPTIONS",null) }
   else { val ta=(lower[i]-hi)/v[i]; val tb=(upper[i]-lo)/v[i]; entry=max(entry,min(ta,tb)); exit=min(exit,max(ta,tb)) }
  }
  return SweptResult(if(entry<=exit) "POSSIBLE_INTERSECTION" else "NO_INTERSECTION_UNDER_ASSUMPTIONS",if(entry<=exit) entry else null)
 }
}
