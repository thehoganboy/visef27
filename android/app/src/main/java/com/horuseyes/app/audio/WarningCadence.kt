package com.horuseyes.app.audio
import com.horuseyes.app.Config
import com.horuseyes.app.budget.BudgetDecision
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min

internal class WarningCadence(private val rate: Int, private val enabled: Boolean=false) {
    private val ring=ByteArray((rate*Config.AUDIO_OCCUPANCY_WINDOW_SEC).toInt())
    val windowFrames: Int get()=ring.size
    val counts=LongArray(4)
    val cumulative=LongArray(4)
    var frames=0L; private set
    private var cursor=0
    private var identity=Int.MIN_VALUE
    private var episode=0.0
    private var distance=Float.NaN
    private var ttc=Float.POSITIVE_INFINITY
    var baselineInterval=0.0; private set
    var scheduledInterval=0.0; private set
    var reason="INITIALIZING"; private set
    var safetyOverride="NONE"; private set

    fun interval(base: Double,id: Int,eligible: Boolean,critical: Boolean,fault: Boolean,z: Float,t: Float): Double {
        val now=frames.toDouble()/rate;val fresh=id!=identity
        val risk=(baselineInterval>0 && base<baselineInterval) || (z.isFinite() && distance.isFinite() && z<distance) || (t.isFinite() && t<ttc)
        identity=id;distance=z;ttc=t
        safetyOverride=if(critical) "CRITICAL" else if(fault) "FAULT" else if(fresh) "NEW_TARGET" else if(risk) "RISK_INCREASE" else "NONE"
        if(fresh || risk || !eligible || critical || fault) episode=now
        reason=if(!enabled) "BASELINE_RESEARCH_DISABLED" else if(!eligible) "BASELINE_UNVERIFIED_OR_DEGRADED" else "FIRST_ALERT_OR_STABILIZING"
        var result=base
        if(enabled && eligible && !critical && !fault && now-episode>=Config.AUDIO_STABLE_WARNING_SEC) {
            if(counts[0].toDouble()/ring.size>Config.AUDIO_WARNING_TARGET) {
                result=max(base,min(Config.AUDIO_WARNING_MAX_INTERVAL_SEC,2*base));reason="WARNING_SOFT_BUDGET"
            } else reason="BASELINE_UNDER_TARGET"
        }
        if(critical) reason="CRITICAL_UNBUDGETED" else if(fault) reason="FAULT_UNBUDGETED"
        baselineInterval=base;scheduledInterval=result;return result
    }
    fun observe(left: Double,right: Double,category: Int,busLeft: Double=left,busRight: Double=right) {
        val present=max(abs(left),abs(right))>Config.AUDIO_OCCUPANCY_THRESHOLD
        val flags=(if(present) 8 else 0) or (if(max(abs(busLeft),abs(busRight))>Config.AUDIO_OCCUPANCY_THRESHOLD) category else 0)
        val old=ring[cursor].toInt()
        for(j in 0..3) { val bit=1 shl j;cumulative[j]+=if(flags and bit!=0) 1L else 0L;counts[j]+=((if(flags and bit!=0) 1 else 0)-(if(old and bit!=0) 1 else 0)).toLong() }
        ring[cursor]=flags.toByte();cursor=(cursor+1)%ring.size;frames++
    }
    companion object {
        fun fresh(at: Double?,now: Double): Boolean=at!=null && at.isFinite() && now.isFinite() && at<=now && now<at+Config.HEALTH_DEADLINE_SEC
        fun eligible(d: BudgetDecision, now: Double?=null): Boolean {
            val e=d.hazardEvidence
            val at=(e["frame_timestamp_s"] as? Number)?.toDouble() ?: return false
            if(!at.isFinite() || (now!=null && !fresh(at,now))) return false
            val provenance=e["uncertainty_provenance"] as? String ?: return false
            return d.isActive && d.cueMode=="SHARP_PING" && d.threatLevel=="WARNING" && d.evidenceState=="CURRENT" && !d.sensorFault &&
                e["frame_timestamp_basis"]=="HEALTH_MONOTONIC" && e["hazard_type"]=="OBSTACLE" && e["calibration_trust"]=="VERIFIED" && e["evidence_status"]=="CURRENT" && e["motion_status"]=="NONCLOSING" && e["motion_uncertainty"]=="VERIFIED_BOUNDED" &&
                provenance.isNotEmpty() && provenance!="UNKNOWN" && provenance!="NOT_QUANTIFIED" &&
                e["numerical_validity"]=="VALID" && e["visual_observability"]=="OBSERVABLE"
        }
    }
}
