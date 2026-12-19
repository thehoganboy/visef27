package com.horuseyes.app.research

import kotlin.math.*

/** Double-precision research math. Never produces BudgetDecision or SAFE. */
internal object InertialGeometry {
    fun quaternion(input: DoubleArray): DoubleArray {
        require(input.size == 4 && input.all { it.isFinite() }) { "QUATERNION" }
        val n = sqrt(input.sumOf { it * it }); require(n.isFinite() && n >= 1e-12) { "QUATERNION" }
        return input.map { it / n }.toDoubleArray()
    }
    fun rotation(input: DoubleArray): DoubleArray {
        val (w,x,y,z) = quaternion(input)
        return doubleArrayOf(1-2*(y*y+z*z),2*(x*y-z*w),2*(x*z+y*w),
            2*(x*y+z*w),1-2*(x*x+z*z),2*(y*z-x*w),2*(x*z-y*w),2*(y*z+x*w),1-2*(x*x+y*y))
    }
    fun slerp(first: DoubleArray, second: DoubleArray, t: Double): DoubleArray {
        require(t.isFinite() && t in 0.0..1.0)
        val a=quaternion(first); var b=quaternion(second); var dot=a.indices.sumOf { a[it]*b[it] }
        if (dot<0) { b=b.map { -it }.toDoubleArray(); dot=-dot }
        dot=dot.coerceIn(-1.0,1.0)
        if (dot>1-1e-14) return quaternion(DoubleArray(4) { a[it]+t*(b[it]-a[it]) })
        val angle=acos(dot)
        return DoubleArray(4) { (sin((1-t)*angle)*a[it]+sin(t*angle)*b[it])/sin(angle) }
    }
    fun transpose(a: DoubleArray)=DoubleArray(9) { a[(it%3)*3+it/3] }
    fun multiply(a: DoubleArray,b: DoubleArray)=DoubleArray(9) { i -> (0..2).sumOf { a[(i/3)*3+it]*b[it*3+i%3] } }
    fun vector(a: DoubleArray,b: DoubleArray)=DoubleArray(3) { i -> (0..2).sumOf { a[i*3+it]*b[it] } }
    fun intrinsics(k: DoubleArray): DoubleArray {
        require(k.size==4 && k.all { it.isFinite() } && k[0]>0 && k[1]>0) { "INTRINSICS" }
        return doubleArrayOf(k[0],0.0,k[2],0.0,k[1],k[3],0.0,0.0,1.0)
    }
    fun inverse(a: DoubleArray): DoubleArray {
        require(a.size==9 && a.all { it.isFinite() })
        val out=doubleArrayOf(a[4]*a[8]-a[5]*a[7],a[2]*a[7]-a[1]*a[8],a[1]*a[5]-a[2]*a[4],
            a[5]*a[6]-a[3]*a[8],a[0]*a[8]-a[2]*a[6],a[2]*a[3]-a[0]*a[5],
            a[3]*a[7]-a[4]*a[6],a[1]*a[6]-a[0]*a[7],a[0]*a[4]-a[1]*a[3])
        val det=a[0]*out[0]+a[1]*out[3]+a[2]*out[6]; require(abs(det)>1e-12)
        return out.map { it/det }.toDoubleArray()
    }
    fun map(a: DoubleArray,p: DoubleArray): DoubleArray {
        val v=vector(a,doubleArrayOf(p[0],p[1],1.0)); require(v.all { it.isFinite() } && abs(v[2])>1e-12)
        return doubleArrayOf(v[0]/v[2],v[1]/v[2])
    }
    fun warp(k1: DoubleArray,k2: DoubleArray,q1: DoubleArray,q2: DoubleArray,p: DoubleArray): DoubleArray {
        val h=multiply(multiply(multiply(intrinsics(k2),transpose(rotation(q2))),rotation(q1)),inverse(intrinsics(k1)))
        require(vector(h,doubleArrayOf(p[0],p[1],1.0))[2]>0) { "BEHIND_CAMERA" }
        return map(h,p)
    }
    private fun product(a: DoubleArray,b: DoubleArray): DoubleArray {
        val v=a.flatMap { x -> b.map { x*it } }; return doubleArrayOf(v.min(),v.max())
    }
    data class Ground(val status: String,val reason: String?=null,val optical: Double?=null,val ray: Double?=null,
        val horizontal: Double?=null,val bounds: DoubleArray?=null,val denominator: DoubleArray?=null) {
        val basis="OPTICAL_AXIS_Z_METERS"; val calibrationStatus="UNVERIFIED"
    }
    fun ground(k: DoubleArray,g: DoubleArray,p: DoubleArray,h: Double,e: DoubleArray,contact: Boolean=false,
        calibrated: Boolean=false,transform: Boolean=false,rectified: Boolean=false,imuValid: Boolean=false,sync: String="UNSYNCED"): Ground {
        fun fail(reason: String,status: String="UNAVAILABLE")=Ground(status,reason)
        if (!contact) return fail("GROUND_CONTACT_UNVERIFIED")
        if (!calibrated || !transform || !rectified) return fail("CALIBRATION_MISSING")
        if (!imuValid || sync !in listOf("HELD","INTERPOLATED")) return fail("IMU_UNSYNCED")
        try {
            intrinsics(k)
            if (g.size!=3 || p.size!=2 || e.size!=10 || !(g+p+doubleArrayOf(h)+e).all { it.isFinite() } || e.any { it<0 }) return fail("INVALID_INPUT")
            if (abs(sqrt(g.sumOf { it*it })-1)>1e-5) return fail("GRAVITY_NOT_UNIT")
            if (h<=0 || h-e[0]<=0) return fail("HEIGHT")
            if (k[0]-e[1]<=0 || k[1]-e[2]<=0) return fail("INTRINSICS")
            val r=doubleArrayOf((p[0]-k[2])/k[0],(p[1]-k[3])/k[1],1.0)
            val d=(0..2).sumOf { g[it]*r[it] }; if (d<=0) return fail("RAY_ABOVE_GROUND")
            val rx=product(doubleArrayOf(p[0]-k[2]-e[5]-e[3],p[0]-k[2]+e[5]+e[3]),doubleArrayOf(1/(k[0]+e[1]),1/(k[0]-e[1])))
            val ry=product(doubleArrayOf(p[1]-k[3]-e[6]-e[4],p[1]-k[3]+e[6]+e[4]),doubleArrayOf(1/(k[1]+e[2]),1/(k[1]-e[2])))
            val dg=2*sin(min(PI,e[7]+e[8]*e[9])/2)
            val ranges=listOf(rx,ry,doubleArrayOf(1.0,1.0)).mapIndexed { i,v -> product(doubleArrayOf(max(-1.0,g[i]-dg),min(1.0,g[i]+dg)),v) }
            val low=ranges.sumOf { it[0] }; val high=ranges.sumOf { it[1] }
            if (low<=0) return fail("HORIZON_UNCERTAINTY","UNKNOWN")
            val z=h/d; val point=r.map { it*z }
            val ray=sqrt(point.sumOf { it*it }); val horizontal=sqrt((0..2).sumOf { (point[it]-h*g[it]).pow(2) })
            val bounds=doubleArrayOf((h-e[0])/high,(h+e[0])/low)
            if (!(doubleArrayOf(z,ray,horizontal)+bounds).all { it.isFinite() }) return fail("NONFINITE")
            return Ground("VALID_RESEARCH",optical=z,ray=ray,horizontal=horizontal,bounds=bounds,denominator=doubleArrayOf(low,high))
        } catch (_: IllegalArgumentException) { return fail("INVALID_INPUT") }
    }
}
