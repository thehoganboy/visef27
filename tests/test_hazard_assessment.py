import json
import math
from pathlib import Path
import unittest
from hazard_assessment import classify,swept_aabb


class HazardTests(unittest.TestCase):
    def test_closing_beyond_legacy_range_and_nonmetric_cue(self):
        from test_pipeline import _he001_obstacle,_he001_detection,_he001_kinematics
        from motion_ttc import KinematicsEngine
        from auditory_budget import AuditoryBudgetManager
        engine=KinematicsEngine()
        for i in range(10):
            obstacle=_he001_obstacle(1,450-10*i,None)[0]
            result=engine.compute(_he001_detection([obstacle]),timestamp=1+i*.05,frame_id=i)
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
            self.assertEqual(classify(d,t,c['type']),c['expected'],c)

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
