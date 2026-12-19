package com.horuseyes.app.research

import kotlin.math.*

internal data class ImuSample(val time: Double,val q: DoubleArray,val gravity: DoubleArray,
    val angular: DoubleArray?,val acceleration: DoubleArray?,val source: String,val timebase: String,
    val quality: String,val timingUncertainty: Double?,val angularTime: Double?=null,val accelerationTime: Double?=null)
internal data class ImuAlignment(val status: String,val q: DoubleArray?=null,val age: Double?=null,
    val timingBound: Double?=null,val observedHz: Double?=null,val generation: Long=0,
    val interpolationBound: Double?=null)
internal data class ImuCapture(val alignment: ImuAlignment,val samples: List<ImuSample>,val generation: Long)

/** Short bounded copy under monitor; no wait for future samples, no device/API dependency. */
internal class ImuBuffer(private val capacity: Int=256,val maxAge: Double=.06) {
    private val samples=ArrayDeque<ImuSample>()
    private var active=false
    private var generation=0L
    @Volatile var rejected=0; private set
    @Volatile var overflow=0; private set
    init { require(capacity>=2 && maxAge.isFinite() && maxAge>0) }
    @Synchronized fun start(): Long { if (!active) { active=true; samples.clear(); generation++ }; return generation }
    @Synchronized fun stop() { active=false; samples.clear(); generation++ }
    @Synchronized fun snapshot(): List<ImuSample> = samples.map { it.copy(q=it.q.copyOf(),gravity=it.gravity.copyOf(),angular=it.angular?.copyOf(),acceleration=it.acceleration?.copyOf()) }
    @Synchronized fun append(input: ImuSample,lease: Long): Boolean {
        val s=input.copy(q=input.q.copyOf(),gravity=input.gravity.copyOf(),angular=input.angular?.copyOf(),acceleration=input.acceleration?.copyOf())
        val valid=try {
            InertialGeometry.quaternion(s.q)
            val vectors=listOfNotNull(s.gravity,s.angular,s.acceleration)
            s.time.isFinite() && s.time>=0 && vectors.all { v -> v.size==3 && v.all { it.isFinite() } } &&
                sqrt(s.gravity.sumOf { it*it })>=1e-6 && s.source.isNotEmpty() && s.timebase.isNotEmpty() &&
                s.quality in listOf("VALID","OS_FUSED_UNVALIDATED","SIMULATED") &&
                (s.timingUncertainty==null || (s.timingUncertainty.isFinite() && s.timingUncertainty>=0))
        } catch (_: IllegalArgumentException) { false }
        if (!valid) { rejected++; if(active && lease==generation) { samples.clear(); generation++ }; return false }
        if (!active || lease!=generation) return false
        val last=samples.lastOrNull()
        if (last!=null && (s.source!=last.source || s.timebase!=last.timebase)) {
            samples.clear(); generation++; rejected++; return false
        }
        if (last!=null && s.time<=last.time) {
            rejected++; if (s.time<last.time) { samples.clear(); generation++ }; return false
        }
        if (samples.size==capacity) { samples.removeFirst(); overflow++ }
        samples.addLast(s)
        return true
    }
    @Synchronized fun capture(t: Double,base: String,verified: Boolean,cameraUncertainty: Double?,angularRateBound: Double?=null): ImuCapture {
        val aligned=at(t,base,verified,cameraUncertainty,angularRateBound)
        return ImuCapture(aligned,snapshot(),generation)
    }
    companion object {
        // Endpoint triangle routes on SO(3); excludes orientation/clock budgets.
        fun interpolationBound(a: DoubleArray,b: DoubleArray,gap: Double,age: Double,rate: Double?): Double? {
            if(rate==null || !rate.isFinite() || rate<0 || !gap.isFinite() || gap<=0 || !age.isFinite() || age<0 || age>gap) return null
            val qa=InertialGeometry.quaternion(a); val qb=InertialGeometry.quaternion(b)
            val theta=2*acos(min(1.0,abs(qa.indices.sumOf { qa[it]*qb[it] })))
            return min(PI,(rate+theta/gap)*min(age,gap-age))
        }
    }
    fun at(t: Double,base: String,verified: Boolean,cameraUncertainty: Double?,angularRateBound: Double?=null): ImuAlignment {
        val data: List<ImuSample>; val running: Boolean; val epoch: Long
        synchronized(this) { data=samples.toList(); running=active; epoch=generation }
        fun fail(reason: String)=ImuAlignment(reason,generation=epoch)
        if (!verified || !t.isFinite() || (cameraUncertainty!=null && (!cameraUncertainty.isFinite() || cameraUncertainty<0))) return fail("UNSYNCED")
        if (!running || data.isEmpty()) return fail("UNAVAILABLE")
        if (data.any { it.timebase!=base }) return fail("UNSYNCED")
        val a=data.lastOrNull { it.time<=t } ?: return fail("UNAVAILABLE")
        val age=t-a.time; if (age>maxAge) return fail("STALE")
        val b=data.firstOrNull { it.time>=t }
        if (b!=null && b.time-a.time>maxAge) return fail("STALE")
        val cameraBound=cameraUncertainty ?: return fail("UNSYNCED")
        val au=a.timingUncertainty ?: return fail("UNSYNCED")
        if (b!=null && b.timingUncertainty==null) return fail("UNSYNCED")
        val interpolated=b!=null && b.time>a.time
        if (interpolated && b!!.time-a.time>maxAge) return fail("STALE")
        val q=if (interpolated) InertialGeometry.slerp(a.q,b!!.q,age/(b.time-a.time)) else InertialGeometry.quaternion(a.q)
        val timing=cameraBound+if (interpolated) max(au,b!!.timingUncertainty!!) else au
        val motion=if(interpolated) interpolationBound(a.q,b!!.q,b.time-a.time,age,angularRateBound)
            else if(age==0.0) 0.0 else angularRateBound?.takeIf { it.isFinite() && it>=0 }?.let { min(PI,it*age) }
        val gaps=data.zipWithNext { x,y -> y.time-x.time }.sorted()
        val median=if (gaps.isEmpty()) null else if (gaps.size%2==1) gaps[gaps.size/2] else (gaps[gaps.size/2-1]+gaps[gaps.size/2])/2
        synchronized(this) { if (!active || generation!=epoch) return fail("UNAVAILABLE") }
        return ImuAlignment(if (interpolated) "INTERPOLATED" else "HELD",q,age,timing,median?.let { 1/it },epoch,motion)
    }
}
