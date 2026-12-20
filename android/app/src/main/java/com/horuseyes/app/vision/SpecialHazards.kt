package com.horuseyes.app.vision
import android.graphics.Rect
import com.horuseyes.app.Config
import kotlin.math.*
internal object SpecialHazards {
 fun detect(raw: FloatArray,w: Int,h: Int,metric: (Float)->Float): List<Obstacle> {
  if(w<=0 || h<=0 || raw.size!=w*h || raw.any { !it.isFinite() || it<=0 }) return emptyList()
  val top=max(1,(h*Config.TOP_MASK_RATIO).toInt()); val bot=(h*(1-Config.BOTTOM_MASK_RATIO)).toInt()
  fun quantile(v: List<Float>,p: Double): Float {
   val s=v.sorted(); val x=(s.size-1)*p; val i=x.toInt(); return (s[i]+(s[min(i+1,s.size-1)]-s[i])*(x-i)).toFloat()
  }
  val out=mutableListOf<Obstacle>(); val upper=raw.take(top*w)
  val fg=metric(quantile(upper,.85)); val bg=metric(quantile(upper,.30))
  if(fg<bg-Config.OVERHEAD_DEPTH_DELTA_CM && fg<Config.DIST_WARNING_CM)
   out.add(Obstacle(-2,w/2,top/2,Rect(w/4,0,w*3/4,top),0f,fg,.6f,Float.NaN,modeText="OVERHEAD_HAZARD"))
  val a=raw.slice(max(0,bot-max(1,(h*.05).toInt()))*w until bot*w); val b=raw.drop(bot*w)
  if(a.isNotEmpty() && b.isNotEmpty()) {
   val above=quantile(a,.5); val below=quantile(b,.5)
   if(abs(above-below)/max(above,1f)>Config.DROP_OFF_GRADIENT_THRESH && below<above*.6f)
    out.add(Obstacle(-1,w/2,(bot+h)/2,Rect(w/4,bot,w*3/4,h),0f,Float.NaN,.6f,Float.NaN,modeText="DROP_OFF_HAZARD"))
  }
  return out
 }
}
