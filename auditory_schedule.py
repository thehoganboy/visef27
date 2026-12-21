"""Render-owner-only scheduling. Source clocks and hazard classification never enter here."""
import math
import numpy as np
import config


def evidence_fresh(at,now):
    return (not isinstance(at,bool) and isinstance(at,(int,float)) and isinstance(now,(int,float))
        and math.isfinite(at) and math.isfinite(now) and at<=now<at+config.HEALTH_DEADLINE_SEC)


def adaptive_eligible(decision):
    e=decision.hazard_evidence
    at=e.get("frame_timestamp_s")
    if not isinstance(at,(int,float)) or not math.isfinite(at): return False
    return (decision.is_active and decision.cue_mode=='SHARP_PING' and decision.threat_level=='WARNING' and decision.evidence_state=='CURRENT' and not decision.sensor_fault
        and e.get('frame_timestamp_basis')=='HEALTH_MONOTONIC' and e.get('hazard_type')=='OBSTACLE' and e.get('calibration_trust')=='VERIFIED' and e.get('evidence_status')=='CURRENT'
        and e.get('motion_status')=='NONCLOSING' and e.get('motion_uncertainty')=='VERIFIED_BOUNDED'
        and e.get('uncertainty_provenance') not in (None,'','UNKNOWN','NOT_QUANTIFIED') and e.get('numerical_validity')=='VALID'
        and e.get('visual_observability')=='OBSERVABLE')


class WarningCadence:
    """Fixed sample window, four bus bit flags per frame; no callback I/O or locks.

    Category 1/2/4 is the renderer's isolated warning/critical/fault bus; bit 8 is
    actual final mixed PCM including earcons. Stereo presence means either ear.
    A zero-padded W-second window is used even during startup.
    """
    def __init__(self, sample_rate, enabled=False, capacity=4096):
        self.sample_rate=sample_rate;self.enabled=enabled
        self.window=int(round(config.AUDIO_OCCUPANCY_WINDOW_SEC*sample_rate))
        self.ring=np.zeros(self.window,np.uint8);self.sums=[0,0,0,0];self.cumulative=[0,0,0,0]
        self.cursor=0;self.frames=0;self.episode=0;self.prior_id=None
        self.prior_distance=math.nan;self.prior_ttc=math.inf
        self.baseline_interval=self.scheduled_interval=0.0
        self.reason='INITIALIZING';self.override='NONE'
        self.flags=np.zeros(capacity,np.uint8);self.bits=np.zeros(capacity,np.uint8)
        self.a=np.zeros(capacity,np.float32);self.b=np.zeros(capacity,np.float32)
        self.present=np.zeros(capacity,np.bool_)

    def interval(self,base,identity,eligible,critical,fault,distance,ttc):
        now=self.frames/self.sample_rate
        new=identity!=self.prior_id
        risk=(self.baseline_interval>0 and base<self.baseline_interval) or (math.isfinite(distance) and math.isfinite(self.prior_distance) and distance<self.prior_distance) or (math.isfinite(ttc) and ttc<self.prior_ttc)
        self.prior_id=identity;self.prior_distance=distance;self.prior_ttc=ttc
        self.override='CRITICAL' if critical else 'FAULT' if fault else 'NEW_TARGET' if new else 'RISK_INCREASE' if risk else 'NONE'
        if new or risk or not eligible or critical or fault: self.episode=now
        self.reason='BASELINE_RESEARCH_DISABLED' if not self.enabled else 'BASELINE_UNVERIFIED_OR_DEGRADED' if not eligible else 'FIRST_ALERT_OR_STABILIZING'
        scheduled=base
        if self.enabled and eligible and not critical and not fault and now-self.episode>=config.AUDIO_STABLE_WARNING_SEC:
            if self.sums[0]/self.window>config.AUDIO_WARNING_TARGET:
                scheduled=max(base,min(config.AUDIO_WARNING_MAX_INTERVAL_SEC,2*base))
                self.reason='WARNING_SOFT_BUDGET'
            else: self.reason='BASELINE_UNDER_TARGET'
        if critical: self.reason="CRITICAL_UNBUDGETED"
        elif fault: self.reason="FAULT_UNBUDGETED"
        self.baseline_interval=base;self.scheduled_interval=scheduled
        return scheduled

    def _presence(self,left,right,n):
        np.abs(left,out=self.a[:n]);np.abs(right,out=self.b[:n])
        np.maximum(self.a[:n],self.b[:n],out=self.a[:n])
        np.greater(self.a[:n],config.AUDIO_OCCUPANCY_THRESHOLD,out=self.present[:n])

    def record(self,left,right,bus_left,bus_right,category):
        n=len(left)
        # Larger device blocks are handled in bounded slices of preallocated scratch.
        for start in range(0,n,len(self.flags)):
            count=min(len(self.flags),n-start);end=start+count;f=self.flags[:count]
            f.fill(0)
            if category:
                self._presence(bus_left[start:end],bus_right[start:end],count)
                np.multiply(self.present[:count],category,out=f,casting='unsafe')
            self._presence(left[start:end],right[start:end],count)
            np.multiply(self.present[:count],8,out=self.bits[:count],casting='unsafe')
            np.bitwise_or(f,self.bits[:count],out=f)
            offset=0
            while offset<count:
                size=min(count-offset,self.window-self.cursor)
                old=self.ring[self.cursor:self.cursor+size];new=f[offset:offset+size]
                for j,bit in enumerate((1,2,4,8)):
                    np.bitwise_and(old,bit,out=self.bits[:size]);self.sums[j]-=int(np.count_nonzero(self.bits[:size]))
                    np.bitwise_and(new,bit,out=self.bits[:size]);added=int(np.count_nonzero(self.bits[:size]));self.sums[j]+=added;self.cumulative[j]+=added
                old[:]=new;self.cursor=(self.cursor+size)%self.window;offset+=size
            self.frames+=count

    def telemetry(self):
        """Call on render owner / after render stops, never concurrent mutable inspection."""
        return dict(pcm_time_s=self.frames/self.sample_rate,baseline_interval_s=self.baseline_interval,
            scheduled_interval_s=self.scheduled_interval,occupancy=dict(zip(('warning','critical','fault','total'),(s/self.window for s in self.sums))),
            scheduling_reason=self.reason,safety_override_reason=self.override)
