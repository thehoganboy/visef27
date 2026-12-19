"""HE-006 SI reference core. Research results never represent SAFE evidence.

Hamilton quaternion [w,x,y,z] maps local/device or camera to world (RH Z up).
Camera is RH: X right, Y down, Z forward. Bounds are deterministic intervals,
not confidence scores or calibrated probabilistic safety guarantees.
"""
from collections import deque
from dataclasses import dataclass
import math
import threading
import numpy as np
import config


def unit_quaternion(q):
    q=np.asarray(q,dtype=float)
    if q.shape!=(4,) or not np.isfinite(q).all(): raise ValueError('QUATERNION')
    n=np.linalg.norm(q)
    if not math.isfinite(n) or n<1e-12: raise ValueError('QUATERNION')
    return q/n


def rotation(q):
    w,x,y,z=unit_quaternion(q)
    return np.array([[1-2*(y*y+z*z),2*(x*y-z*w),2*(x*z+y*w)],
                     [2*(x*y+z*w),1-2*(x*x+z*z),2*(y*z-x*w)],
                     [2*(x*z-y*w),2*(y*z+x*w),1-2*(x*x+y*y)]])


def slerp(a,b,t):
    if not math.isfinite(t) or not 0<=t<=1: raise ValueError('INTERPOLATION')
    a,b=unit_quaternion(a),unit_quaternion(b)
    dot=float(a@b)
    if dot<0: b=-b; dot=-dot
    dot=min(1.,max(-1.,dot))
    if dot>1-1e-14: return unit_quaternion(a+t*(b-a))
    angle=math.acos(dot)
    return (math.sin((1-t)*angle)*a+math.sin(t*angle)*b)/math.sin(angle)


def interpolation_bound(a,b,gap,age,angular_rate_bound):
    """SO(3) triangle bound, excluding endpoint orientation and clock errors.

    For u=age/gap and endpoint geodesic theta, each endpoint gives a route
    from the true pose to SLERP: W*age+u*theta or W*(gap-age)+(1-u)*theta.
    See reports/HE-006-R1.md for assumptions/proof and separate error budgets.
    A sampled gyro magnitude is NOT a bound on motion between samples.
    """
    if angular_rate_bound is None: return None
    if not all(math.isfinite(x) for x in (gap,age,angular_rate_bound)) or gap<=0 or not 0<=age<=gap or angular_rate_bound<0:
        return None
    theta=2*math.acos(min(1.,abs(float(unit_quaternion(a)@unit_quaternion(b)))))
    return min(math.pi,(angular_rate_bound+theta/gap)*min(age,gap-age))


@dataclass(frozen=True)
class IMUSample:
    timestamp: float
    quaternion: tuple
    gravity_down_m_s2: tuple
    angular_velocity_rad_s: tuple | None
    linear_acceleration_m_s2: tuple | None
    source: str
    timebase: str
    quality: str
    timestamp_uncertainty_s: float | None


class IMUBuffer:
    def __init__(self,capacity=config.RESEARCH_IMU_CAPACITY,sample_interval_s=config.RESEARCH_IMU_INTERVAL_S,freshness_intervals=config.RESEARCH_IMU_FRESHNESS_INTERVALS):
        if capacity<2 or not math.isfinite(sample_interval_s) or sample_interval_s<=0 or freshness_intervals<1: raise ValueError('CONFIG')
        self.samples=deque(maxlen=capacity); self.lock=threading.RLock()
        self.max_age=sample_interval_s*freshness_intervals
        self.active=False; self.generation=0; self.rejected=0; self.overflow=0

    def start(self):
        with self.lock:
            if not self.active: self.active=True; self.samples.clear(); self.generation+=1
            return self.generation

    def stop(self):
        with self.lock: self.active=False; self.samples.clear(); self.generation+=1

    def append(self,sample,lease):
        try:
            sample=IMUSample(sample.timestamp,tuple(sample.quaternion),tuple(sample.gravity_down_m_s2),
                tuple(sample.angular_velocity_rad_s) if sample.angular_velocity_rad_s is not None else None,
                tuple(sample.linear_acceleration_m_s2) if sample.linear_acceleration_m_s2 is not None else None,
                sample.source,sample.timebase,sample.quality,sample.timestamp_uncertainty_s)
            unit_quaternion(sample.quaternion)
            vectors=[sample.gravity_down_m_s2]+[v for v in (sample.angular_velocity_rad_s,sample.linear_acceleration_m_s2) if v is not None]
            if not all(len(v)==3 and np.isfinite(v).all() for v in vectors): raise ValueError('VECTOR')
            if not math.isfinite(sample.timestamp) or sample.timestamp<0: raise ValueError('TIME')
            if sample.timestamp_uncertainty_s is not None and (not math.isfinite(sample.timestamp_uncertainty_s) or sample.timestamp_uncertainty_s<0): raise ValueError('TIME')
            if np.linalg.norm(sample.gravity_down_m_s2)<1e-6 or not sample.source or not sample.timebase or sample.quality not in ('VALID','OS_FUSED_UNVALIDATED','SIMULATED'): raise ValueError('QUALITY')
        except (ValueError,TypeError):
            with self.lock:
                self.rejected+=1
                if self.active and lease==self.generation: self.samples.clear(); self.generation+=1
            return False
        with self.lock:
            if not self.active or lease!=self.generation: return False
            if self.samples and (sample.source!=self.samples[-1].source or sample.timebase!=self.samples[-1].timebase):
                self.samples.clear(); self.generation+=1; self.rejected+=1; return False
            if self.samples and sample.timestamp<=self.samples[-1].timestamp:
                self.rejected+=1
                if sample.timestamp<self.samples[-1].timestamp: self.samples.clear(); self.generation+=1
                return False
            if len(self.samples)==self.samples.maxlen: self.overflow+=1
            self.samples.append(sample)
            return True

    def capture(self,*args,**kwargs):
        """Linearizable immutable trace/alignment/epoch; lifecycle cannot split it."""
        with self.lock:
            aligned=self.at(*args,**kwargs)
            return dict(alignment=aligned,samples=tuple(self.samples),generation=self.generation)

    def at(self,timestamp,timebase,verified_clock=False,camera_uncertainty_s=0,angular_rate_bound=None):
        with self.lock: samples=list(self.samples); active=self.active; generation=self.generation
        def fail(reason): return dict(status=reason,quaternion=None,generation=generation)
        if verified_clock is not True or timestamp is None or not math.isfinite(timestamp): return fail('UNSYNCED')
        if camera_uncertainty_s is not None and (not math.isfinite(camera_uncertainty_s) or camera_uncertainty_s<0): return fail('UNSYNCED')
        if not active or not samples: return fail('UNAVAILABLE')
        if any(s.timebase!=timebase for s in samples): return fail('UNSYNCED')
        before=[s for s in samples if s.timestamp<=timestamp]
        if not before: return fail('UNAVAILABLE')
        a=before[-1]; age=timestamp-a.timestamp
        if age>self.max_age: return fail('STALE')
        after=next((s for s in samples if s.timestamp>=timestamp),None)
        if after and after.timestamp-a.timestamp>self.max_age: return fail('STALE')
        if camera_uncertainty_s is None or a.timestamp_uncertainty_s is None or (after and after.timestamp_uncertainty_s is None): return fail('UNSYNCED')
        if after and after.timestamp>a.timestamp:
            gap=after.timestamp-a.timestamp
            if gap>self.max_age: return fail('STALE')
            q=slerp(a.quaternion,after.quaternion,age/gap); status='INTERPOLATED'
            timing=camera_uncertainty_s+max(a.timestamp_uncertainty_s,after.timestamp_uncertainty_s)
            motion=interpolation_bound(a.quaternion,after.quaternion,gap,age,angular_rate_bound)
        else:
            q=unit_quaternion(a.quaternion); status='HELD'
            timing=camera_uncertainty_s+a.timestamp_uncertainty_s
            motion=0. if age==0 else (angular_rate_bound*age if angular_rate_bound is not None and math.isfinite(angular_rate_bound) and angular_rate_bound>=0 else None)
        intervals=np.diff([s.timestamp for s in samples])
        with self.lock:
            if not self.active or self.generation!=generation: return fail('UNAVAILABLE')
        return dict(status=status,quaternion=q.tolist(),gravity_down_unit=(rotation(q).T@np.array([0,0,-1])).tolist(),
            age_s=age,timing_bound_s=timing,interpolation_bound_rad=motion,quality=a.quality,source=a.source,generation=generation,
            observed_hz=float(1/np.median(intervals)) if len(intervals) else None)


def intrinsics(k):
    k=np.asarray(k,dtype=float)
    if k.shape!=(4,) or not np.isfinite(k).all() or min(k[:2])<=0: raise ValueError('INTRINSICS')
    fx,fy,cx,cy=k
    return np.array([[fx,0,cx],[0,fy,cy],[0,0,1.]])


def map_pixel(matrix,pixel):
    matrix=np.asarray(matrix,float)
    if matrix.shape!=(3,3) or not np.isfinite(matrix).all(): raise ValueError('IMAGE_TRANSFORM')
    out=matrix@np.r_[pixel,1.]
    if not np.isfinite(out).all() or abs(out[2])<1e-12: raise ValueError('IMAGE_TRANSFORM')
    return out[:2]/out[2]


def rotation_warp(k1,k2,q1,q2,pixel):
    h=intrinsics(k2)@rotation(q2).T@rotation(q1)@np.linalg.inv(intrinsics(k1))
    ray=h@np.r_[pixel,1.]
    if not np.isfinite(ray).all() or ray[2]<=0: raise ValueError('BEHIND_CAMERA')
    return dict(pixel=(ray[:2]/ray[2]).tolist(),homography=h.tolist())


def product(a,b):
    values=[x*y for x in a for y in b]
    return min(values),max(values)


def ground_depth(request):
    def fail(reason,status='UNAVAILABLE'): return dict(status=status,reason=reason,basis='OPTICAL_AXIS_Z_METERS',optical_m=None,ray_m=None,horizontal_m=None,bounds_m=None,calibration_status='UNVERIFIED')
    if request.get('contact') is not True: return fail('GROUND_CONTACT_UNVERIFIED')
    if not all(request.get(k) is True for k in ('calibrated','transform_valid','rectified')): return fail('CALIBRATION_MISSING')
    if request.get('imu_valid') is not True or request.get('sync') not in ('HELD','INTERPOLATED'): return fail('IMU_UNSYNCED')
    try:
        k=np.asarray(request['k'],float); intrinsics(k)
        g=np.asarray(request['gravity'],float); pixel=np.asarray(request['pixel'],float)
        h=float(request['height']); e=np.asarray(request['bounds'],float)
        # Bounds: height, fx, fy, cx, cy, u, v, orientation rad, timing sec, angular-rate bound rad/s.
        if g.shape!=(3,) or pixel.shape!=(2,) or e.shape!=(10,) or not np.isfinite(np.r_[g,pixel,h,e]).all() or np.any(e<0): return fail('INVALID_INPUT')
        if abs(np.linalg.norm(g)-1)>1e-5: return fail('GRAVITY_NOT_UNIT')
        if h<=0 or h-e[0]<=0: return fail('HEIGHT')
        if k[0]-e[1]<=0 or k[1]-e[2]<=0: return fail('INTRINSICS')
        ray=np.r_[(pixel-k[2:])/k[:2],1.]
        d=float(g@ray)
        if d<=0: return fail('RAY_ABOVE_GROUND')
        rx=product((pixel[0]-k[2]-e[5]-e[3],pixel[0]-k[2]+e[5]+e[3]),(1/(k[0]+e[1]),1/(k[0]-e[1])))
        ry=product((pixel[1]-k[3]-e[6]-e[4],pixel[1]-k[3]+e[6]+e[4]),(1/(k[1]+e[2]),1/(k[1]-e[2])))
        dg=2*math.sin(min(math.pi,e[7]+e[8]*e[9])/2)
        intervals=[product((max(-1,g[i]-dg),min(1,g[i]+dg)),r) for i,r in enumerate((rx,ry,(1,1)))]
        low,high=sum(v[0] for v in intervals),sum(v[1] for v in intervals)
        if low<=0: return fail('HORIZON_UNCERTAINTY','UNKNOWN')
        z=h/d; point=z*ray; norm=float(np.linalg.norm(point)); horizontal=float(np.linalg.norm(point-h*g))
        bounds=[(h-e[0])/high,(h+e[0])/low]
        if not np.isfinite([z,norm,horizontal,*bounds]).all(): return fail('NONFINITE')
        return dict(status='VALID_RESEARCH',reason=None,basis='OPTICAL_AXIS_Z_METERS',optical_m=z,ray_m=norm,
            horizontal_m=horizontal,bounds_m=bounds,denominator_interval=[low,high],calibration_status='UNVERIFIED')
    except (KeyError,ValueError,TypeError,IndexError): return fail('INVALID_INPUT')
