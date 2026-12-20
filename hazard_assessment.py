"""HE-007 deterministic evidence policy. No audio scheduling or IMU dependency."""
from dataclasses import dataclass, asdict
import math
import config


def classify(distance_cm, closing_time_s, hazard_type='OBSTACLE', motion_status='UNKNOWN'):
    """Legacy transport names; SAFE means only NO_HAZARD_OBSERVED, never path clearance.

    Conservative policy deliberately ignores bbox-center/pan: unknown overlap
    cannot exclude collision. Infinity denotes an observed nonclosing trajectory
    only when accompanied by a motion status in HazardEvidence.
    """
    metric=math.isfinite(distance_cm) and distance_cm>0
    closing=math.isfinite(closing_time_s) and closing_time_s>=0
    if (metric and distance_cm<=config.DIST_CRITICAL_CM) or (closing and closing_time_s<=config.TTC_CRITICAL): return 'CRITICAL'
    if hazard_type == 'SATURATION': return 'CRITICAL'
    if hazard_type in ('DROP_OFF','OVERHEAD','SATURATION'): return 'WARNING'
    if (metric and distance_cm<config.DIST_WARNING_CM) or (closing and closing_time_s<=config.TTC_WARNING): return 'WARNING'
    return 'SAFE' if metric and ((motion_status=='NONCLOSING' and closing_time_s==math.inf) or (motion_status=='CLOSING' and closing)) else 'UNKNOWN'


def hazard_type(mode):
    if mode.startswith(('CRITICAL_SATURATED','SATURATION')): return 'SATURATION'
    return next((t for t in ('DROP_OFF','OVERHEAD','SATURATION') if mode.startswith(t)), 'OBSTACLE')


@dataclass(frozen=True)
class HazardEvidence:
    track_id: int
    frame_timestamp_s: float
    distance_cm: float | None = None
    measurement_basis: str = 'UNKNOWN'
    relative_closing_velocity_cm_s: float | None = None
    motion_status: str = 'UNKNOWN'
    closing_time_s: float | None = None
    closing_status: str = 'UNKNOWN'
    geometric_collision_time_s: float | None = None
    geometry_applicability: str = 'UNVERIFIED'
    position_extent: dict | None = None
    path_overlap: str = 'UNKNOWN'
    hazard_type: str = 'OBSTACLE'
    numerical_validity: str = 'UNKNOWN'
    visual_observability: str = 'UNKNOWN'
    calibration_trust: str = 'UNVERIFIED'
    motion_uncertainty: str = 'UNKNOWN'
    uncertainty_provenance: str = 'NOT_QUANTIFIED'
    physical_level: str = 'UNKNOWN'
    reason_codes: tuple = ()
    evidence_status: str = 'UNVERIFIED'
    raw_estimated_closing_velocity_cm_s: float | None = None
    filtered_closing_velocity_cm_s: float | None = None
    motion_evidence_reason: str = 'INSUFFICIENT_HISTORY'
    frame_timestamp_basis: str = 'HEALTH_MONOTONIC'
    measurement_timestamp_s: float | None = None
    measurement_timestamp_basis: str = 'CALLER_SUPPLIED_UNVERIFIED'

    def to_dict(self):
        record=asdict(self);record['reason_codes']=list(record['reason_codes']);return record


def estimate_motion(times, distances, previous_filtered=0.0):
    """Raw OLS, legacy filtered velocity, and directional evidence are independent.

    Zero after displacement/deadband filtering is never stationary evidence.
    Mixed window directions withhold confirmation, including an EMA-lag reversal.
    No bound on distance error is available to certify noisy/exact stationarity.
    """
    if len(times)<2:
        return math.nan, 0.0, 'UNKNOWN', 'INSUFFICIENT_HISTORY'
    if any(not math.isfinite(x) for x in [*times,*distances]) or any(b<=a for a,b in zip(times,times[1:])):
        return math.nan, 0.0, 'UNKNOWN', 'INVALID_MEASUREMENT_TIME'
    ts=[t-times[0] for t in times]; tm=sum(ts)/len(ts); dm=sum(distances)/len(distances)
    denom=sum((t-tm)**2 for t in ts)
    if denom<=1e-9:
        return math.nan, 0.0, 'UNKNOWN', 'UNDERDETERMINED_TIME'
    raw=-sum((t-tm)*(d-dm) for t,d in zip(ts,distances))/denom
    if not math.isfinite(raw):
        return math.nan, 0.0, 'UNKNOWN', 'NONFINITE_ESTIMATE'
    if len(ts)<3:
        return raw, 0.0, 'UNKNOWN', 'INSUFFICIENT_HISTORY'
    net=distances[0]-distances[-1]; spread=max(distances)-min(distances)
    if spread<config.MOTION_DISP_THRESHOLD_CM or abs(net)<config.MIN_NET_DISPLACEMENT_CM:
        return raw, 0.0, 'UNKNOWN', 'BELOW_DISPLACEMENT_CONFIRMATION'
    filtered=raw if previous_filtered==0 else config.VELOCITY_SMOOTHING*raw+(1-config.VELOCITY_SMOOTHING)*previous_filtered
    if not math.isfinite(filtered):
        return raw, 0.0, 'UNKNOWN', 'NONFINITE_ESTIMATE'
    if abs(filtered)<config.VZ_DEADBAND_CM_S:
        filtered=0.0
    steps=[a-b for a,b in zip(distances,distances[1:])]
    if any(s>0 for s in steps) and any(s<0 for s in steps):
        return raw, filtered, 'UNKNOWN', 'DIRECTION_REVERSAL_OR_NOISE'
    if raw>=config.VZ_MIN_APPROACH_CM_S and filtered>=config.VZ_MIN_APPROACH_CM_S and net>=config.MIN_NET_DISPLACEMENT_CM:
        return raw, filtered, 'CLOSING', 'CONFIRMED_CLOSING_TREND'
    if raw<=-config.VZ_MIN_APPROACH_CM_S and filtered<=-config.VZ_MIN_APPROACH_CM_S and net<=-config.MIN_NET_DISPLACEMENT_CM:
        return raw, filtered, 'NONCLOSING', 'CONFIRMED_RECEDING_TREND'
    return raw, filtered, 'UNKNOWN', 'BELOW_VELOCITY_CONFIRMATION'


def swept_aabb(body_min,body_max,obstacle_min,obstacle_max,velocity,horizon,
               position_error=None,velocity_error=None,provenance=None):
    """Research-only outer envelope, X right/Y down/Z forward, SI meters/seconds.

    Inflate obstacle by ep + ev*horizon per axis. Every bounded constant-speed
    realization lies in this moving outer box; absence is not a safe-path claim.
    Independent axis slabs intersect in time. Equality counts as contact.
    """
    unavailable=dict(status='UNAVAILABLE',earliest_possible_s=None,research_only=True)
    vectors=[body_min,body_max,obstacle_min,obstacle_max,velocity,position_error,velocity_error]
    if not provenance or any(v is None or len(v)!=3 or not all(math.isfinite(x) for x in v) for v in vectors): return unavailable
    if not math.isfinite(horizon) or horizon<=0 or any(x<0 for v in vectors[-2:] for x in v): return unavailable
    if any(body_min[i]>body_max[i] or obstacle_min[i]>obstacle_max[i] for i in range(3)): return unavailable
    entry,exit=0.,horizon
    for i in range(3):
        error=position_error[i]+velocity_error[i]*horizon
        lo,hi=obstacle_min[i]-error,obstacle_max[i]+error
        if not all(math.isfinite(x) for x in (error,lo,hi)): return unavailable
        v=velocity[i]
        if v==0:
            if hi<body_min[i] or lo>body_max[i]: return dict(status='NO_INTERSECTION_UNDER_ASSUMPTIONS',earliest_possible_s=None,research_only=True)
        else:
            a,b=(body_min[i]-hi)/v,(body_max[i]-lo)/v
            entry=max(entry,min(a,b)); exit=min(exit,max(a,b))
    return dict(status='POSSIBLE_INTERSECTION' if entry<=exit else 'NO_INTERSECTION_UNDER_ASSUMPTIONS',
                earliest_possible_s=entry if entry<=exit else None,research_only=True)


def intentional_nonmetric(scene):
    """Missing range on an explicit special candidate is not a hardware fault."""
    return math.isnan(scene.dist_cm) and bool(scene.all_obstacles) and math.isnan(scene.all_obstacles[0].dist_cm) and hazard_type(scene.all_obstacles[0].mode_text)!='OBSTACLE'


def evidence_for(obstacle,timestamp,ttc=math.nan,velocity=math.nan,motion_status='UNKNOWN'):
    kind=hazard_type(obstacle.mode_text)
    metric=math.isfinite(obstacle.dist_cm) and obstacle.dist_cm>0
    level=classify(obstacle.dist_cm,ttc,kind,motion_status)
    return HazardEvidence(track_id=obstacle.id,frame_timestamp_s=timestamp,
        distance_cm=obstacle.dist_cm if metric else None,
        measurement_basis=getattr(obstacle,'measurement_basis','METRIC_ESTIMATED_UNVERIFIED') if metric else 'NONMETRIC_CUE',
        relative_closing_velocity_cm_s=velocity if math.isfinite(velocity) and motion_status!='UNKNOWN' else None,
        motion_status=motion_status,closing_time_s=ttc if math.isfinite(ttc) and ttc>=0 else None,
        closing_status='CLOSING' if math.isfinite(ttc) and ttc>=0 else 'NONCLOSING' if motion_status=='NONCLOSING' and ttc==math.inf else 'UNKNOWN',
        position_extent={'image_bbox_xywh':list(obstacle.bbox),'pan':obstacle.pan if math.isfinite(obstacle.pan) else None},hazard_type=kind,
        numerical_validity='VALID' if metric else 'NONMETRIC' if kind!='OBSTACLE' else 'INVALID',
        visual_observability=getattr(obstacle,'quality_state','OBSERVABLE'),
        physical_level='NO_HAZARD_OBSERVED' if level=='SAFE' else level,
        reason_codes=(('SPECIAL_'+kind) if kind!='OBSTACLE' else 'LEGACY_DISTANCE_OR_CLOSING_POLICY',),
        evidence_status='UNVERIFIED')
