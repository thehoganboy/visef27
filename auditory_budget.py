"""Allocate the single auditory stream by safety class, then by priority."""

from dataclasses import dataclass, field, replace
import math

import config
from hazard_assessment import classify, hazard_type, intentional_nonmetric, evidence_for
from depth_engine import ObstacleDetectionResult, SingleObstacle
from motion_ttc import COASTING_DURATION_SEC, KinematicsResult, is_real_obstacle


@dataclass(frozen=True)
class BudgetDecision:
    is_active: bool = False
    pan: float = 0.0
    proximity: float = 0.0
    dist_cm: float = math.nan
    ttc: float = math.nan
    priority_score: float = 0.0
    volume_factor: float = 0.0
    safe_direction: str = "NONE"
    guidance_state: str = "PATH_UNVERIFIED"
    cue_mode: str = "MUTED"
    suppressed_count: int = 0
    threat_level: str = "UNKNOWN"
    velocity_z: float = math.nan
    active_obstacle_id: int = 0
    suppressed_obstacles: list = field(default_factory=list)
    evidence_state: str = "UNVERIFIED"  # CURRENT, STALE, UNVERIFIED, FAULT
    sensor_fault: bool = False
    hazard_evidence: dict = field(default_factory=dict)
    evidence_age_seconds: float = 0.0


    def __post_init__(self):
        if self.evidence_state=="STALE" and self.hazard_evidence:
            object.__setattr__(self,'hazard_evidence',{**self.hazard_evidence,'evidence_status':'STALE'})


@dataclass(frozen=True)
class _Candidate:
    obstacle: SingleObstacle
    dist_cm: float
    ttc: float
    proximity: float
    threat: str
    score: float


class AuditoryBudgetManager:
    def __init__(self, *, time_based=None):
        self.time_based = config.AUDIO_TIME_HYSTERESIS_RESEARCH if time_based is None else time_based
        self._selection_time = self._active_since = self._pending_since = None
        self.current_active_id = None
        self.active_hold_counter = 0
        self.pending_switch_id = None
        self.pending_switch_counter = 0
        self.current_cue_mode = "MUTED"
        self.HYSTERESIS_BOOST = 1.15
        self.MIN_HOLD_FRAMES = 5
        self.SWITCH_CONFIRM_FRAMES = 3

        self._last_timestamp = None
        self._last_decision = None
        self._last_hazard = None
        self._last_seen = None

    @staticmethod
    def _compute_priority_score(ttc: float, proximity: float, dist_cm: float) -> float:
        kinetic = 1.0 / max(ttc, config.TTC_EPSILON) if math.isfinite(ttc) and ttc >= 0 else 0.0
        static = (80.0 / max(10.0, dist_cm)) ** 1.5 if math.isfinite(dist_cm) else 0.0
        return kinetic + static + 0.25 * proximity

    def _candidate(self, obstacle, kinematics):
        dist = obstacle.dist_cm if math.isfinite(obstacle.dist_cm) and obstacle.dist_cm > 0 else math.nan
        ttc = (kinematics.obstacle_ttcs or {}).get(obstacle.id, math.nan)
        if not ttc >= 0:
            ttc = math.nan
        prox = min(1.0, max(0.0, obstacle.proximity)) if math.isfinite(obstacle.proximity) else 0.0
        threat = kinematics.obstacle_threats.get(obstacle.id)
        if threat=="SAFE" and kinematics.hazard_evidence.get(obstacle.id,{}).get("physical_level")!="NO_HAZARD_OBSERVED": threat="UNKNOWN"
        if threat is None: threat = classify(dist, ttc, hazard_type(obstacle.mode_text))
        return _Candidate(obstacle, dist, ttc, prox, threat, self._compute_priority_score(ttc, prox, dist))

    def _reset_switch(self, active_id=None):
        self._active_since = self._selection_time
        self._pending_since = None
        self.current_active_id = active_id
        self.active_hold_counter = int(active_id is not None)
        self.pending_switch_id = None
        self.pending_switch_counter = 0

    def _select(self, eligible):
        critical = [candidate for candidate in eligible if candidate.threat == "CRITICAL"]
        if critical:
            winner = max(critical, key=lambda c: (c.score, -c.obstacle.id))
            self._reset_switch(winner.obstacle.id)
            return winner

        top = max(eligible, key=lambda c: (
            c.score * (self.HYSTERESIS_BOOST if c.obstacle.id == self.current_active_id else 1.0),
            -c.obstacle.id,
        ))
        current = next((c for c in eligible if c.obstacle.id == self.current_active_id), None)
        if current is None:
            self._reset_switch(top.obstacle.id)
            return top
        if top is current:
            self.active_hold_counter += 1
            self.pending_switch_id = None
            self.pending_switch_counter = 0
            return current

        if self.pending_switch_id != top.obstacle.id:
            self.pending_switch_id = top.obstacle.id
            self.pending_switch_counter = 0
            self._pending_since = self._selection_time
        self.pending_switch_counter += 1
        legacy = self.pending_switch_counter >= self.SWITCH_CONFIRM_FRAMES or (
            self.active_hold_counter >= self.MIN_HOLD_FRAMES and self.pending_switch_counter >= 2)
        elapsed = self._selection_time-self._pending_since if self._selection_time is not None and self._pending_since is not None else -1.0
        held = self._selection_time-self._active_since if self._selection_time is not None and self._active_since is not None else -1.0
        timed = elapsed+1e-9>=config.AUDIO_CONFIRM_SEC or (held+1e-9>=config.AUDIO_HOLD_SEC and elapsed+1e-9>=config.AUDIO_FAST_CONFIRM_SEC)
        if timed if self.time_based else legacy:
            self._reset_switch(top.obstacle.id)
            return top
        self.active_hold_counter += 1
        return current

    def coordinate(self, obs_res: ObstacleDetectionResult, kinematics_res: KinematicsResult) -> BudgetDecision:
        timestamp = kinematics_res.frame_timestamp
        if (timestamp is None or not math.isfinite(timestamp) or
            (self._last_timestamp is not None and timestamp <= self._last_timestamp)):
            # Reject without touching any timer, counter, retention or watermark.
            # A cached CURRENT must not become fresh proof at the health gate.
            previous = self._last_decision or BudgetDecision()
            state = "STALE" if previous.evidence_state == "STALE" else "FAULT"
            return replace(previous, evidence_state=state, sensor_fault=True,
                hazard_evidence={**previous.hazard_evidence, "evidence_status":state} if previous.hazard_evidence else {})

        self._selection_time = timestamp
        all_obs = obs_res.all_obstacles or []
        candidates = [self._candidate(o, kinematics_res) for o in all_obs if is_real_obstacle(o)]
        eligible = [c for c in candidates if c.threat in ("WARNING", "CRITICAL")]
        sensor_fault = (
            not obs_res.is_valid or obs_res.is_zero_lux_blind
            or (not math.isfinite(obs_res.dist_cm) and not intentional_nonmetric(obs_res))
            or any(not math.isfinite(dist) for dist in obs_res.sector_dists.values())
            or obs_res.mode_text.startswith(("SENSOR_", "VISUAL_EVIDENCE_DEGRADED"))
            or any(o.mode_text.startswith(("SENSOR_", "VISUAL_EVIDENCE_DEGRADED")) for o in all_obs)
            or obs_res.validity_state in ("SENSOR_FAULT", "DEGRADED", "UNOBSERVABLE")
            or obs_res.quality_state in ("DEGRADED", "UNOBSERVABLE")
        )

        stale = self._last_hazard
        missing = stale is not None and (sensor_fault or not any(
            c.obstacle.id == stale.active_obstacle_id and c.threat != "UNKNOWN" and (math.isfinite(c.dist_cm) or hazard_type(c.obstacle.mode_text)!='OBSTACLE')
            for c in candidates
        ))
        if missing and timestamp is not None and self._last_seen is not None and (
            timestamp <= self._last_seen + COASTING_DURATION_SEC
        ) and (not eligible or (
            stale.threat_level == "CRITICAL" and all(c.threat != "CRITICAL" for c in eligible)
        )):
            suppressed = [c.obstacle for c in candidates]
            decision = replace(
                stale, evidence_state="STALE", evidence_age_seconds=timestamp - self._last_seen,
                sensor_fault=sensor_fault, safe_direction="NONE", guidance_state="HAZARD_DETECTED",
                suppressed_obstacles=suppressed, suppressed_count=len(suppressed),
            )
            self._reset_switch()
        elif eligible:
            winner = self._select(eligible)
            obstacle = winner.obstacle
            uncertainty = obstacle.uncertainty_score
            if not math.isfinite(uncertainty) or uncertainty >= config.UNCERTAINTY_BLUR_THRESHOLD:
                cue_mode = "ACOUSTIC_BLUR"
            elif uncertainty <= config.UNCERTAINTY_SHARP_THRESHOLD or self.current_cue_mode == "MUTED":
                cue_mode = "SHARP_PING"
            else:
                cue_mode = self.current_cue_mode
            self.current_cue_mode = cue_mode

            guidance = kinematics_res.guidance_state
            if guidance not in ("HAZARD_BLOCKED (STOP)", "DROP_OFF_WARNING"):
                guidance = "HAZARD_DETECTED"
            suppressed = [c.obstacle for c in candidates if c.obstacle.id != obstacle.id]
            velocity = (kinematics_res.obstacle_vzs or {}).get(obstacle.id, math.nan)
            decision = BudgetDecision(
                is_active=True, pan=min(1.0, max(-1.0, obstacle.pan)) if math.isfinite(obstacle.pan) else 0.0,
                proximity=winner.proximity, dist_cm=winner.dist_cm, ttc=winner.ttc,
                priority_score=winner.score, volume_factor=1.0,
                safe_direction="STOP" if kinematics_res.safe_direction == "STOP" else "NONE",
                guidance_state=guidance, cue_mode=cue_mode,
                suppressed_count=len(suppressed), threat_level=winner.threat,
                velocity_z=velocity if math.isfinite(velocity) else math.nan, active_obstacle_id=obstacle.id,
                suppressed_obstacles=suppressed, evidence_state="CURRENT", sensor_fault=sensor_fault,
                hazard_evidence=kinematics_res.hazard_evidence.get(obstacle.id) or evidence_for(obstacle,timestamp or 0,winner.ttc,velocity).to_dict(),
            )
            # Retain the exact audible winner. A degraded frame must not refresh its age.
            if not sensor_fault:
                self._last_hazard = decision
                self._last_seen = timestamp
        else:
            self._reset_switch()
            self.current_cue_mode = "MUTED"
            self._last_hazard = None
            self._last_seen = None
            decision = BudgetDecision(
                threat_level="SAFE" if not missing and not sensor_fault and candidates and all(
                    c.threat == "SAFE" for c in candidates
                ) else "UNKNOWN",
                suppressed_count=len(candidates), suppressed_obstacles=[c.obstacle for c in candidates],
                evidence_state="FAULT" if sensor_fault else "UNVERIFIED", sensor_fault=sensor_fault,
            )

        self._last_timestamp = timestamp
        self._last_decision = decision
        return decision
