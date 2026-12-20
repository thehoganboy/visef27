import json
import math
from pathlib import Path
import unittest
from hazard_assessment import classify,swept_aabb


class HazardTests(unittest.TestCase):
    def test_detector_health_to_pcm_and_expiry(self):
        import numpy as np
        import config
        from depth_engine import DepthEstimator,inference_health_error
        from motion_ttc import KinematicsEngine
        from auditory_budget import AuditoryBudgetManager
        from system_health import SystemHealth,Phase
        from audio_synth import SpatialAudioEngine
        image=np.random.default_rng(7007).integers(30,220,(120,160,3),dtype=np.uint8)
        for kind in ('DROP_OFF','OVERHEAD','SATURATION'):
            raw=np.full((120,160),135.,np.float32)
            if kind=='DROP_OFF': raw[102:]=50
            elif kind=='OVERHEAD': raw[:18,:40]=420
            else: raw[:]=1200
            # Real detector, no ORT needed to isolate downstream behavior.
            scene=DepthEstimator.__new__(DepthEstimator).detect_obstacle(np.zeros_like(raw),raw,frame_bgr=image)
            self.assertIsNone(inference_health_error(scene))
            self.assertTrue(any(__import__('hazard_assessment').hazard_type(o.mode_text)==kind for o in scene.all_obstacles))
            self.assertTrue(all(__import__('hazard_assessment').hazard_type(o.mode_text)!='OBSTACLE' for o in scene.all_obstacles))
            now=[1.]; health=SystemHealth(audio_enabled=False,clock=lambda:now[0])
            self.assertTrue(health.camera_frame(1,now[0])); ticket=health.begin(1,now[0])
            kin=KinematicsEngine().compute(scene,now[0],1, measurement_timestamp=now[0])
            decision=AuditoryBudgetManager().coordinate(scene,kin)
            self.assertTrue(health.finish(ticket,decision)); self.assertEqual(health.snapshot().phase,Phase.OPERATIONAL)
            selected=health.output(); self.assertTrue(selected.is_active)
            self.assertFalse(selected.sensor_fault)
            self.assertEqual(selected.hazard_evidence['hazard_type'],kind)
            self.assertEqual(selected.hazard_evidence['calibration_trust'],'UNVERIFIED')
            print('[HE007_EVIDENCE] '+json.dumps(selected.hazard_evidence,allow_nan=False))
            if kind=='DROP_OFF': self.assertTrue(math.isnan(selected.dist_cm))
            audio=SpatialAudioEngine(open_stream=False); audio.update_state(selected)
            pcm=np.zeros((config.AUDIO_BLOCKSIZE,2),np.float32)
            audio._audio_callback(pcm,config.AUDIO_BLOCKSIZE,None,None)
            self.assertGreater(float(np.max(np.abs(pcm))),.01)
            if kind=='SATURATION':
                now[0]+=.5
                self.assertEqual(health.output().hazard_evidence['evidence_status'],'STALE')
                self.assertEqual(health.output().threat_level,'CRITICAL')
                now[0]+=.11
            else: now[0]+=.61
            self.assertTrue(health.output().sensor_fault)
            self.assertFalse(health.output().is_active)

    def test_config_and_unknown_conformance(self):
        from unittest.mock import patch
        import config
        from hazard_assessment import hazard_type
        with patch.object(config,'DIST_CRITICAL_CM',45):
            self.assertEqual(classify(44,math.inf),'CRITICAL')
        for t in (-1,math.inf,math.nan): self.assertEqual(classify(260,t),'UNKNOWN')
        self.assertEqual(classify(260,math.inf,motion_status='NONCLOSING'),'SAFE')
        self.assertEqual(hazard_type('CRITICAL_SATURATED (Lens)'), 'SATURATION')
        self.assertEqual(classify(math.nan,math.nan,'SATURATION'),'CRITICAL')
        from test_pipeline import _he001_obstacle,_he001_detection
        from depth_engine import inference_health_error
        ordinary=_he001_obstacle(1,math.nan,None)[0]
        special=_he001_obstacle(2,math.nan,None,mode='DROP_OFF_HAZARD')[0]
        self.assertEqual(inference_health_error(_he001_detection([ordinary,special],scene_range=math.nan)),'INFERENCE_ERROR')

    def test_shared_motion_quality_gaps_and_identity(self):
        from test_pipeline import _he001_obstacle,_he001_detection
        from motion_ttc import KinematicsEngine
        for sequence in json.loads(Path('tests/he007_motion_cases.json').read_text())['sequences']:
            engine=KinematicsEngine()
            for i,f in enumerate(sequence['frames']):
                o=_he001_obstacle(1,f['distance_cm'],None)[0]
                o.pan=f.get('pan',0);o.x=f['x'];o.bbox=(o.x-25,75,50,50)
                scene=_he001_detection([o],scene_range=f['distance_cm'])
                kin=engine.compute(scene,f['time_s'],i+1,0 if f['observable'] else 1,
                    measurement_timestamp=(f.get('measurement_time_s',f['time_s']) if f.get('measurement_time_s',f['time_s']) is not None else math.nan),measurement_timestamp_basis=f.get('measurement_basis','SHARED_FIXTURE_SOURCE_TIME'))
                record=kin.hazard_evidence[o.id]
                self.assertEqual(record['motion_status'],f['motion'],sequence['id'])
                self.assertEqual(record['frame_timestamp_s'],f['time_s'])
                self.assertEqual(record['measurement_timestamp_s'],f.get('measurement_time_s',f['time_s']))
                for key,actual in [('raw_expected','raw_estimated_closing_velocity_cm_s'),('filtered_expected','filtered_closing_velocity_cm_s'),('ttc_expected','closing_time_s')]:
                    if f.get(key) is not None: self.assertAlmostEqual(record[actual],f[key],delta=.001,msg=sequence['id'])
                if f['motion']=='UNKNOWN': self.assertIsNone(record['relative_closing_velocity_cm_s'])
                self.assertEqual(record['physical_level'],'NO_HAZARD_OBSERVED' if f['expected']=='SAFE' else f['expected'],sequence['id'])
                if sequence['id']=='separate_source_and_health_clocks' and f['motion']=='CLOSING':
                    from auditory_budget import AuditoryBudgetManager
                    from system_health import SystemHealth
                    h=SystemHealth(audio_enabled=False,clock=lambda:f['time_s'])
                    h.camera_frame(1,f['time_s'])
                    decision=AuditoryBudgetManager().coordinate(scene,kin)
                    self.assertTrue(h.finish(h.begin(1,f['time_s']),decision))
                    self.assertEqual(h.output().threat_level,'CRITICAL')
                    self.assertEqual(h.output().hazard_evidence['frame_timestamp_s'],f['time_s'])
                self.assertIs(kin,engine.compute(scene,f['time_s'],i+1, measurement_timestamp=f['time_s']))

    def test_actual_evidence_contract(self):
        import jsonschema
        from hazard_assessment import evidence_for
        from test_pipeline import _he001_obstacle
        schema=json.loads(Path('models/hazard-evidence.schema.json').read_text())
        obstacle=_he001_obstacle(1,260,None)[0]
        record=evidence_for(obstacle,1).to_dict()
        jsonschema.validate(record,schema)
        record['physical_level']='NO_HAZARD_OBSERVED'
        with self.assertRaises(jsonschema.ValidationError): jsonschema.validate(record,schema)

    def test_shared_geometry_and_bounded_randomized(self):
        import numpy as np
        for c in json.loads(Path('tests/he007_geometry_cases.json').read_text())['cases']:
            r=swept_aabb(**c['input']); self.assertEqual(r['status'],c['expected']['status'],c['id'])
            if c['expected']['time'] is not None: self.assertAlmostEqual(r['earliest_possible_s'],c['expected']['time'])
        rng=np.random.default_rng(7007)
        for _ in range(512):
            position=rng.uniform(-.1,.1,3); velocity=rng.uniform(-.03,.03,3)
            a=np.array([-.1,-.1,3]); b=np.array([.1,.1,3.1]); v=np.array([0,0,-2])
            args=dict(body_min=[-.3,-.9,-.2],body_max=[.3,.9,.2],obstacle_min=a,obstacle_max=b,
                velocity=v,horizon=3,position_error=[.1]*3,velocity_error=[.03]*3,provenance='SIMULATED boxes')
            bounded=swept_aabb(**args)
            args.update(obstacle_min=a+position,obstacle_max=b+position,velocity=v+velocity,position_error=[0]*3,velocity_error=[0]*3)
            realized=swept_aabb(**args)
            if realized['earliest_possible_s'] is not None:
                self.assertIsNotNone(bounded['earliest_possible_s'])
                self.assertLessEqual(bounded['earliest_possible_s'],realized['earliest_possible_s']+1e-12)

    def test_closing_beyond_legacy_range_and_nonmetric_cue(self):
        from test_pipeline import _he001_obstacle,_he001_detection,_he001_kinematics
        from motion_ttc import KinematicsEngine
        from auditory_budget import AuditoryBudgetManager
        engine=KinematicsEngine()
        for i in range(10):
            obstacle=_he001_obstacle(1,450-10*i,None)[0]
            result=engine.compute(_he001_detection([obstacle]),timestamp=1+i*.05,frame_id=i, measurement_timestamp=1 + i * 0.05)
        self.assertTrue(math.isfinite(result.obstacle_ttcs[obstacle.id]))
        self.assertGreater(obstacle.dist_cm,250)
        hole=_he001_obstacle(2,math.nan,None,mode='DROP_OFF_HAZARD')[0]
        decision=AuditoryBudgetManager().coordinate(_he001_detection([hole]),_he001_kinematics([(hole,math.nan)],1))
        self.assertTrue(decision.is_active)
        self.assertEqual(decision.threat_level,'WARNING')
        self.assertTrue(math.isnan(decision.dist_cm))

    def test_shared_policy(self):
        for c in json.loads(Path('tests/he007_hazard_cases.json').read_text())['cases']:
            d=c['distance_cm'] if c['distance_cm'] is not None else math.nan
            t=math.inf if c['closing_time_s']=='INF' else c['closing_time_s'] if c['closing_time_s'] is not None else math.nan
            self.assertEqual(classify(d,t,c['type'],c['motion_status']),c['expected'],c)

    def test_swept_research_only(self):
        args=dict(body_min=[-.3,-.9,-.2],body_max=[.3,.9,.2],obstacle_min=[-.1,-.1,3],
            obstacle_max=[.1,.1,3.1],velocity=[0,0,-2],horizon=3,
            position_error=[0]*3,velocity_error=[0]*3,provenance='SYNTHETIC exact boxes; body parameters are experimental')
        r=swept_aabb(**args)
        self.assertAlmostEqual(r['earliest_possible_s'],1.4)
        self.assertTrue(r['research_only'])
        args['obstacle_min'][0]=.5; args['obstacle_max'][0]=.6
        self.assertEqual(swept_aabb(**args)['status'],'NO_INTERSECTION_UNDER_ASSUMPTIONS')
        args['position_error']=[.3,0,0]
        self.assertEqual(swept_aabb(**args)['status'],'POSSIBLE_INTERSECTION')
        args['provenance']=None
        self.assertEqual(swept_aabb(**args)['status'],'UNAVAILABLE')
