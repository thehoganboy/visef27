"""Monotonic pipeline health and the single fail-safe output gate."""

from dataclasses import dataclass, replace
from enum import Enum
import math
import threading
import time

import config
from auditory_budget import BudgetDecision
from motion_ttc import COASTING_DURATION_SEC


class Phase(str, Enum):
    INITIALIZING = "INITIALIZING"
    OPERATIONAL = "OPERATIONAL"
    DEGRADED = "DEGRADED"
    FAULT = "FAULT"
    RECOVERING = "RECOVERING"
    PAUSED = "PAUSED"


@dataclass(frozen=True)
class Ticket:
    key: int
    captured_at: float
    generation: int


@dataclass(frozen=True)
class HealthSnapshot:
    phase: Phase
    reasons: tuple[str, ...]
    decision: BudgetDecision
    frame_key: int | None
    muted: bool
    audio_failed: bool


class SystemHealth:
    """Updates are short and serialized. Inference and device I/O run outside this lock."""

    def __init__(self, *, audio_enabled=True, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.started_at = clock()
        self.audio_enabled = audio_enabled
        self.audio_at = None
        self.audio_error = False
        self.camera_at = None
        self.camera_key = None
        self.camera_error = False
        self.camera_unobservable = False
        self.claimed_key = None
        self.generation = 0
        self.inflight = None
        self.proof = None
        self.latest_decision = BudgetDecision()
        self.last_critical = None
        self.critical_generation = None
        self.inference_error = None
        self.audio_recovered_at = None
        self.paused = False
        self.muted = False
        self.interrupted = False

    def camera_frame(self, key, captured_at, *, visible=True):
        with self.lock:
            now = self.clock()
            if (key <= 0 or not math.isfinite(captured_at) or captured_at > now
                    or now >= captured_at + config.HEALTH_DEADLINE_SEC
                    or (self.camera_key is not None and key <= self.camera_key)
                    or (self.camera_at is not None and captured_at <= self.camera_at)):
                return False
            self.camera_key = key
            self.camera_at = captured_at
            self.camera_error = False
            if not visible and not self.camera_unobservable:
                self._invalidate()
            self.camera_unobservable = not visible
            return True

    def camera_failure(self):
        with self.lock:
            if not self.camera_error:
                self.camera_error = True
                self._invalidate()

    def audio_progress(self):
        with self.lock:
            now = self.clock()
            if self.audio_error or (self.audio_at is not None and now >= self.audio_at + config.HEALTH_DEADLINE_SEC):
                self.audio_recovered_at = now
                self.interrupted = True
            self.audio_error = False
            self.audio_at = now

    def audio_failure(self):
        with self.lock:
            self.audio_error = True
            self.audio_at = None

    def inference_failed(self, reason="INFERENCE_ERROR"):
        with self.lock:
            self.inference_error = reason
            self._invalidate()

    def set_paused(self, paused):
        with self.lock:
            if self.paused != paused:
                self.paused = paused
                self.started_at = self.clock()
                self.claimed_key = self.camera_key
                self._invalidate()
                self.last_critical = None

    def set_muted(self, muted):
        with self.lock:
            self.muted = muted

    def _invalidate(self):
        self.generation += 1
        self.proof = None
        self.interrupted = True

    def begin(self, key, captured_at):
        with self.lock:
            now = self.clock()
            if (self.paused or self.camera_error or self.camera_unobservable or self.inflight is not None
                    or key != self.camera_key or captured_at != self.camera_at
                    or (self.claimed_key is not None and key <= self.claimed_key)
                    or now >= captured_at + config.HEALTH_DEADLINE_SEC):
                return None
            self.claimed_key = key
            self.inflight = Ticket(key, captured_at, self.generation)
            return self.inflight

    def can_complete(self, ticket):
        with self.lock:
            return self._accepted(ticket, self.clock())

    def _accepted(self, ticket, now):
        return (self.inflight is ticket and ticket.generation == self.generation and not self.paused
                and not self.camera_error and now < ticket.captured_at + config.HEALTH_DEADLINE_SEC)

    def finish(self, ticket, decision=None, *, error=None):
        with self.lock:
            valid = self._accepted(ticket, self.clock())
            if self.inflight is ticket:
                self.inflight = None
            if not valid:
                return False
            if error is not None:
                self.inference_error = error
                self._invalidate()
                return False
            if decision is None:
                raise ValueError("A successful inference requires an auditory decision")
            if decision.sensor_fault or decision.evidence_state == "FAULT":
                self.inference_error = "VISUAL_EVIDENCE"
                self._invalidate()
                return False
            self.inference_error = None
            self.proof = ticket
            self.latest_decision = decision
            if decision.is_active and decision.threat_level == "CRITICAL":
                if decision.evidence_state == "CURRENT":
                    self.last_critical = (ticket.captured_at, decision)
                    self.critical_generation = ticket.generation
            elif self.last_critical is not None:
                seen_at, hazard = self.last_critical
                verified_update = (
                    decision.evidence_state == "CURRENT"
                    and ticket.generation == self.critical_generation
                    and decision.active_obstacle_id == hazard.active_obstacle_id
                    and decision.threat_level in ("WARNING", "SAFE")
                )
                if self.clock() >= seen_at + COASTING_DURATION_SEC or verified_update:
                    self.last_critical = None
            return True

    def snapshot(self):
        with self.lock:
            return self._snapshot(self.clock())

    def output(self):
        state = self.snapshot()
        if state.muted:
            return replace(state.decision, is_active=False, cue_mode="MUTED", sensor_fault=False)
        return state.decision

    def _snapshot(self, now):
        deadline = config.HEALTH_DEADLINE_SEC
        camera_wait = self.camera_at is None
        camera_failed = self.camera_error or now >= (self.started_at if camera_wait else self.camera_at) + deadline
        audio_wait = self.audio_enabled and self.audio_at is None
        audio_failed = self.audio_enabled and (self.audio_error or now >= (
            self.started_at if audio_wait else self.audio_at
        ) + deadline)
        proof = self.proof
        fresh = proof is not None and now < proof.captured_at + deadline
        working = self.inflight is not None and now < self.inflight.captured_at + deadline
        overdue = self.inflight is not None and not working
        inference_failed = overdue or (
            not fresh and not working and now >= (
                self.started_at if proof is None else proof.captured_at
            ) + deadline
        )
        reasons = []
        if camera_failed:
            reasons.append("CAMERA")
        if audio_failed:
            reasons.append("AUDIO")
        retained = self.last_critical is not None and (
            self.latest_decision.evidence_state != "CURRENT"
            or self.latest_decision.active_obstacle_id != self.last_critical[1].active_obstacle_id
            or self.latest_decision.threat_level != "CRITICAL"
        )
        expired_coast = self.latest_decision.evidence_state == "STALE" and (
            self.last_critical is None or now >= self.last_critical[0] + COASTING_DURATION_SEC
        )
        evidence_error = self.inference_error or ("VISUAL_EVIDENCE" if self.camera_unobservable else None)
        if evidence_error is None and (expired_coast or retained):
            evidence_error = "TRACK_LOST"
        if evidence_error:
            reasons.append(evidence_error)
        elif inference_failed and not camera_failed:
            reasons.append("INFERENCE_TIMEOUT")
        hard_fault = camera_failed or audio_failed or overdue or (
            "INFERENCE_TIMEOUT" in reasons or self.inference_error == "INFERENCE_ERROR"
        )

        if self.paused:
            phase = Phase.PAUSED
        elif hard_fault:
            self.interrupted = True
            phase = Phase.FAULT
        elif evidence_error:
            self.interrupted = True
            phase = Phase.DEGRADED
        elif (fresh and not audio_wait and not camera_wait and (
            self.audio_recovered_at is None or proof.captured_at > self.audio_recovered_at
        )):
            phase = Phase.OPERATIONAL
            self.interrupted = True
        else:
            phase = Phase.RECOVERING if self.interrupted else Phase.INITIALIZING

        # A timeout cannot leave a cached operational proof eligible after recovery.
        if hard_fault and proof is not None and (camera_failed or overdue):
            self.proof = None

        seen = self.last_critical
        stale = seen is not None and now < seen[0] + COASTING_DURATION_SEC
        failed = phase in (Phase.FAULT, Phase.DEGRADED, Phase.RECOVERING)
        decision = BudgetDecision()
        frame_key = None
        if not self.paused:
            if phase == Phase.OPERATIONAL and (self.latest_decision.evidence_state != "STALE" or stale):
                decision = self.latest_decision
                frame_key = proof.key
            elif failed and stale:
                decision = replace(
                    seen[1], evidence_state="STALE", evidence_age_seconds=now - seen[0],
                    sensor_fault=True, safe_direction="NONE", guidance_state="HAZARD_DETECTED",
                    suppressed_obstacles=[], suppressed_count=0,
                )
            elif failed:
                decision = BudgetDecision(sensor_fault=True, evidence_state="FAULT")
        return HealthSnapshot(phase, tuple(reasons), decision, frame_key, self.muted, audio_failed)
