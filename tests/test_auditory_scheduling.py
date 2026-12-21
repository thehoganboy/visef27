import json
import math
from pathlib import Path
import unittest
import numpy as np
from auditory_schedule import WarningCadence
from auditory_budget import AuditoryBudgetManager,BudgetDecision
from audio_synth import SpatialAudioEngine


class SchedulingTests(unittest.TestCase):
    def test_shared_timestamp_integrity(self):
        from reproduce_he008_r1 import frames
        doc=json.loads(Path('tests/he008_scheduling_cases.json').read_text())
        for case in doc['timestamp_integrity']:
            for timed in (False,True):
                for f,d,b in frames(case,timed):
                    with self.subTest(case=case['id'],timed=timed,frame=f):
                        self.assertEqual(d.active_obstacle_id,f['expected_time' if timed else 'expected_legacy'])
                        self.assertEqual(d.evidence_state,f['evidence'])
                        self.assertEqual(d.sensor_fault,f['rejected'])
                        self.assertEqual(d.hazard_evidence.get('frame_timestamp_s'),f['proof_at'])
                        self.assertEqual(b._last_seen,f['proof_at'])
                        if b._last_timestamp is None:
                            self.assertIsNone(b._active_since);self.assertIsNone(b._pending_since)

    def test_rejected_timestamp_cannot_refresh_health_retention_or_adaptive(self):
        from reproduce_he008_r1 import frames
        from system_health import SystemHealth
        from auditory_schedule import adaptive_eligible
        case=next(c for c in json.loads(Path('tests/he008_scheduling_cases.json').read_text())['timestamp_integrity'] if c['id']=='invalid-critical-does-not-refresh-retention')
        clock=[10.0];health=SystemHealth(audio_enabled=False,clock=lambda:clock[0])
        for i,(f,d,b) in enumerate(frames(case,True)):
            clock[0]=10+i*.08
            health.camera_frame(i+1,clock[0]);ticket=health.begin(i+1,clock[0])
            if f['rejected']:
                self.assertFalse(adaptive_eligible(d))
                self.assertFalse(health.finish(ticket,d))
                self.assertEqual(health.last_critical[0],10)
            elif i==0:
                self.assertTrue(health.finish(ticket,d))
        clock[0]=10.61
        self.assertFalse(health.output().is_active)

    def test_production_default_selection_matches_a0(self):
        from benchmark_audio_budget import load_base
        from test_pipeline import _he001_obstacle,_he001_detection,_he001_kinematics
        old=load_base('he008_r1_selection_a0','auditory_budget.py').AuditoryBudgetManager()
        modern=AuditoryBudgetManager()
        self.assertFalse(modern.time_based)
        self.assertFalse(SpatialAudioEngine(open_stream=False).cadence.enabled)
        for i in range(512):
            pairs=[_he001_obstacle(1,35 if i%31==0 else 45 if i%7<3 else 75,None,pan=-.5,proximity=.8),
                   _he001_obstacle(2,65,None,pan=.5,proximity=.8)]
            scene=_he001_detection([o for o,_ in pairs]);kin=_he001_kinematics(pairs,10+i/30)
            a=old.coordinate(scene,kin);b=modern.coordinate(scene,kin)
            for field in ('active_obstacle_id','threat_level','evidence_state','pan','proximity','dist_cm','cue_mode','volume_factor'):
                self.assertEqual(getattr(a,field),getattr(b,field),(i,field))

    def test_invalid_timestamp_revokes_previously_eligible_warning_proof(self):
        from test_pipeline import _he001_obstacle,_he001_detection,_he001_kinematics
        from auditory_schedule import adaptive_eligible
        b=AuditoryBudgetManager(time_based=True);o=_he001_obstacle(1,100,None)[0]
        kin=_he001_kinematics([(o,math.inf)],10)
        kin.hazard_evidence={1:{**self.warning().hazard_evidence,'frame_timestamp_s':10}}
        self.assertTrue(adaptive_eligible(b.coordinate(_he001_detection([o]),kin)))
        for at in (None,math.nan,math.inf,10,9):
            kin.frame_timestamp=at
            self.assertFalse(adaptive_eligible(b.coordinate(_he001_detection([o]),kin)))
            self.assertEqual(b._last_seen,10)

    def test_shared_hysteresis_fps_and_timestamp_rejection(self):
        from test_pipeline import _he001_obstacle,_he001_detection,_he001_kinematics
        for case in json.loads(Path('tests/he008_scheduling_cases.json').read_text())['hysteresis']:
            budget=AuditoryBudgetManager(time_based=True)
            for f in case['frames']:
                b=_he001_obstacle(2,65,None)[0]
                a=_he001_obstacle(1,45 if f['challenger'] else 75,1.01 if f['challenger'] else None)[0]
                kin=_he001_kinematics([(b,math.inf),(a,1.01 if f['challenger'] else math.inf)],float(f['at']))
                d=budget.coordinate(_he001_detection([a,b]),kin)
                self.assertEqual(d.active_obstacle_id,f['expected'],(case['id'],f))
                self.assertEqual(d.threat_level,'WARNING')

    def test_shared_monotonic_freshness_and_frozen_current_proof(self):
        from auditory_schedule import evidence_fresh
        for c in json.loads(Path('tests/he008_scheduling_cases.json').read_text())['freshness']:
            at=None if c['at'] is None else float(c['at'])
            self.assertEqual(evidence_fresh(at,float(c['now'])),c['expected'])
        clock=[0.0];audio=SpatialAudioEngine(open_stream=False,research_adaptive=True,clock=lambda:clock[0])
        audio.update_state(self.warning());out=np.zeros((441,2),np.float32)
        for i in range(400): clock[0]=i*.01;audio._audio_callback(out,441,None,None)
        self.assertEqual(audio.cadence.scheduled_interval,audio.cadence.baseline_interval)
        self.assertEqual(audio.cadence.reason,'BASELINE_UNVERIFIED_OR_DEGRADED')

    def test_shared_cadence_and_exact_pcm_window(self):
        for c in json.loads(Path('tests/he008_scheduling_cases.json').read_text())['cadence']:
            p=WarningCadence(1000,c['enabled'])
            for s in c['steps']:
                n=s['frames'];x=np.ones(n,dtype=np.float32)
                p.record(x,x,x,x,s['category'])
                interval=p.interval(s['base'],s['id'],s['eligible'],s['critical'],s['fault'],
                    s['z'] if s['z'] is not None else math.nan,math.inf if s['ttc']=='INF' else s['ttc'])
                self.assertAlmostEqual(interval,s['expected'])
        p=WarningCadence(1000)
        x=np.ones(1000,np.float32);z=np.zeros(5000,np.float32)
        p.record(x,x,x,x,1);self.assertAlmostEqual(p.sums[0]/p.window,.2)
        p.record(z,z,z,z,0);self.assertEqual(p.sums,[0,0,0,0])

    @staticmethod
    def warning(verified=True):
        return BudgetDecision(is_active=True,threat_level='WARNING',active_obstacle_id=1,dist_cm=100,
            proximity=.6,ttc=math.inf,volume_factor=1,cue_mode='SHARP_PING',evidence_state='CURRENT',
            hazard_evidence=dict(frame_timestamp_s=0.0,frame_timestamp_basis='HEALTH_MONOTONIC',hazard_type='OBSTACLE',calibration_trust='VERIFIED' if verified else 'UNVERIFIED',evidence_status='CURRENT',
                motion_status='NONCLOSING',motion_uncertainty='VERIFIED_BOUNDED',uncertainty_provenance='STIPULATED_SYNTHETIC_REFERENCE_ONLY',numerical_validity='VALID',visual_observability='OBSERVABLE'))

    def test_actual_renderer_occupancy_first_onset_and_critical_override(self):
        from dataclasses import replace
        clock=[0.0]
        normal=SpatialAudioEngine(open_stream=False,research_adaptive=False,clock=lambda:clock[0])
        adaptive=SpatialAudioEngine(open_stream=False,research_adaptive=True,clock=lambda:clock[0])
        d=self.warning();normal.update_state(d);adaptive.update_state(d)
        a=np.zeros((441,2),np.float32);b=a.copy();counts=[0,0]
        for block in range(700):
            clock[0]=block*.01
            fresh=replace(d,hazard_evidence={**d.hazard_evidence,"frame_timestamp_s":clock[0]})
            normal.update_state(fresh);adaptive.update_state(fresh)
            normal._audio_callback(a,441,None,None);adaptive._audio_callback(b,441,None,None)
            if block==0: np.testing.assert_array_equal(a,b)
            self.assertTrue(np.isfinite(b).all());self.assertLessEqual(float(np.max(np.abs(b))),1)
            counts[0]+=np.count_nonzero(np.max(np.abs(a),axis=1)>1e-4)
            counts[1]+=np.count_nonzero(np.max(np.abs(b),axis=1)>1e-4)
        self.assertLess(counts[1],counts[0])
        from depth_engine import DepthEstimator,inference_health_error
        from motion_ttc import KinematicsEngine
        from system_health import SystemHealth
        image=np.random.default_rng(8008).integers(30,220,(120,160,3),dtype=np.uint8)
        raw=np.full((120,160),1200,np.float32)
        scene=DepthEstimator.__new__(DepthEstimator).detect_obstacle(np.zeros_like(raw),raw,frame_bgr=image)
        self.assertIsNone(inference_health_error(scene))
        clock[0]=7.0
        kin=KinematicsEngine().compute(scene,7.0,1)
        decision=AuditoryBudgetManager().coordinate(scene,kin)
        health=SystemHealth(audio_enabled=False,clock=lambda:7.0)
        health.camera_frame(1,7.0);self.assertTrue(health.finish(health.begin(1,7.0),decision))
        adaptive.set_fault_mode("SYSTEM_FAULT")
        adaptive.update_state(health.output())
        adaptive._audio_callback(b,441,None,None)
        self.assertGreater(float(np.max(np.abs(b))),.01)
        # A fault pulse is also nonzero: inspect PCM spectrum to distinguish the
        # selected saturated critical cue from the 440/330 Hz fault side channel.
        spectrum=np.abs(np.fft.rfft(b[:,0]))**2
        frequencies=np.fft.rfftfreq(len(b),1/44100)
        self.assertGreater(float(spectrum[frequencies>800].sum()),2*float(spectrum[frequencies<700].sum()))
        self.assertGreater(adaptive.cadence.cumulative[1],0)
        self.assertEqual(adaptive.cadence.override,'CRITICAL')
        self.assertEqual(adaptive.cadence.scheduled_interval,adaptive.cadence.baseline_interval)

    def test_unverified_production_evidence_cannot_adapt(self):
        engine=SpatialAudioEngine(open_stream=False,research_adaptive=True)
        engine.update_state(self.warning(False));out=np.zeros((441,2),np.float32)
        for _ in range(600): engine._audio_callback(out,441,None,None)
        self.assertEqual(engine.cadence.reason,'BASELINE_UNVERIFIED_OR_DEGRADED')
        self.assertEqual(engine.cadence.scheduled_interval,engine.cadence.baseline_interval)

    def test_a0_bus_taps_and_disabled_cadence_preserve_exact_pcm(self):
        from benchmark_audio_budget import load_base
        from dataclasses import replace
        plain=load_base('he008_plain_test','audio_synth.py').SpatialAudioEngine(open_stream=False)
        tapped=load_base('he008_tapped_test','audio_synth.py',True).SpatialAudioEngine(open_stream=False)
        modern=SpatialAudioEngine(open_stream=False)
        tapped._he008_bus_l=np.zeros(441,np.float32);tapped._he008_bus_r=np.zeros(441,np.float32)
        a=np.zeros((441,2),np.float32);b=a.copy();c=a.copy()
        for i in range(80):
            d=replace(self.warning(),pan=.5 if i%2 else -.5,proximity=.1+(i%7)/10,
                threat_level='CRITICAL' if 30<=i<50 else 'WARNING',sensor_fault=i>=60,
                cue_mode='ACOUSTIC_BLUR' if i%3 else 'SHARP_PING')
            for e in (plain,tapped,modern):
                e.update_state(d)
                if i==15: e.play_earcon('FLASH_ON')
            plain._audio_callback(a,441,None,None);tapped._audio_callback(b,441,None,None);modern._audio_callback(c,441,None,None)
            np.testing.assert_array_equal(a,b);np.testing.assert_array_equal(a,c)

    def test_eligibility_rejects_deadband_unknown_special_and_fault(self):
        from auditory_schedule import adaptive_eligible
        from dataclasses import replace
        d=self.warning();self.assertTrue(adaptive_eligible(d))
        for field,value in [('calibration_trust','UNVERIFIED'),('frame_timestamp_basis','SOURCE_TIMESTAMP'),('motion_uncertainty','UNKNOWN'),('uncertainty_provenance','NOT_QUANTIFIED'),('motion_status','UNKNOWN'),
                ('numerical_validity','NONMETRIC'),('visual_observability','DEGRADED'),
                ('evidence_status','STALE'),('hazard_type','DROP_OFF'),('hazard_type','OVERHEAD'),('hazard_type','SATURATION')]:
            e={**d.hazard_evidence,field:value,'filtered_closing_velocity_cm_s':0}
            self.assertFalse(adaptive_eligible(replace(d,hazard_evidence=e)))
        for invalid in (replace(d,is_active=False),replace(d,cue_mode='MUTED'),replace(d,cue_mode='ACOUSTIC_BLUR'),replace(d,evidence_state='STALE'),replace(d,sensor_fault=True)):
            self.assertFalse(adaptive_eligible(invalid))

    def test_randomized_order_churn_and_bad_health_timestamps_through_pcm(self):
        from test_pipeline import _he001_obstacle,_he001_detection,_he001_kinematics
        from system_health import SystemHealth
        rng=np.random.default_rng(8008);clock=[0.0]
        h=SystemHealth(audio_enabled=False,clock=lambda:clock[0]);budget=AuditoryBudgetManager()
        audio=SpatialAudioEngine(open_stream=False,research_adaptive=True);out=np.zeros((441,2),np.float32)
        previous=None;accepted=0;critical_onsets=0
        for i in range(512):
            clock[0]=1+i*.02
            timestamp=clock[0] if i%7 else math.nan if i%14 else clock[0]-.1
            pairs=[(_he001_obstacle(int(i*10+j+1),float(rng.choice([35,45,100])),float(rng.choice([.8,1.01,math.inf])),float(rng.uniform(-1,1)))[0],.8 if j==0 else math.inf) for j in range(3)]
            rng.shuffle(pairs)
            if h.camera_frame(i+1,timestamp):
                ticket=h.begin(i+1,timestamp)
                if ticket is not None:
                    d=budget.coordinate(_he001_detection([o for o,_ in pairs]),_he001_kinematics(pairs,timestamp))
                    if h.finish(ticket,d): accepted+=1
            d=h.output();audio.update_state(d);audio._audio_callback(out,441,None,None)
            key=(d.active_obstacle_id,d.threat_level,d.is_active)
            if d.is_active and d.threat_level=='CRITICAL' and key!=previous:
                self.assertGreater(float(np.max(np.abs(out))),.01)
                self.assertEqual(audio.cadence.scheduled_interval,audio.cadence.baseline_interval)
                critical_onsets+=1
            self.assertTrue(np.isfinite(out).all());previous=key
        self.assertGreater(accepted,400);self.assertGreater(critical_onsets,200)
