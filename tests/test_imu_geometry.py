import copy
import json
import math
from pathlib import Path
import unittest
import numpy as np
from imu_geometry import IMUSample,IMUBuffer,ground_depth,rotation,slerp,rotation_warp,map_pixel
from replay_imu_geometry import replay


def sample(t,uncertainty=.001):
    return IMUSample(t,(1,0,0,0),(0,0,-9.80665),(0,0,0),None,'SIMULATED','SIM','SIMULATED',uncertainty)


class InertialGeometryTests(unittest.TestCase):
    def test_replay_missing_calibration_clock_and_image_transform(self):
        q=[math.sqrt(.5),-math.sqrt(.5),0,0]
        samples=[dict(timestamp_s=t,quaternion_wxyz=q,gravity_down_m_s2=[0,9.80665,0],angular_velocity_rad_s=[0,0,0],
                      linear_acceleration_m_s2=None,source='SIM',timebase='SIM',quality='SIMULATED',timestamp_uncertainty_s=.001) for t in (1,1.02)]
        packet=dict(data_kind='SIMULATED_BLENDER',camera_source_s=1.01,camera_timebase='SIM',clock_verified=True,imu_samples=samples,
                    ground_contacts=[dict(pixel=[420,440],verified_ground_contact=True)])
        calibration=dict(camera_timing_bound_s=.001,camera_to_device_wxyz=[1,0,0,0],height_m=1.2,k=[500,500,320,240],
            bounds=[.02,2,2,1,1,.5,.5,.005,.001,.2],transform_verified=True,pixel_transform_verified=True,
            image_to_calibrated=np.eye(3).tolist(),intrinsics_verified=True,rectified=True,imu_validated=True)
        out=replay(packet,calibration)
        self.assertAlmostEqual(out['points'][0]['result']['optical_m'],3)
        self.assertEqual(out['calibration_status'],'UNVERIFIED')
        self.assertEqual(replay(packet)['geometry_coverage'],0)
        packet['clock_verified']=False; self.assertEqual(replay(packet,calibration)['geometry_coverage'],0)
        packet['clock_verified']=True
        image_rotation=np.array([[0,-1,479],[1,0,0],[0,0,1.]])
        packet['ground_contacts'][0]['pixel']=map_pixel(image_rotation,[420,440]).tolist()
        calibration['image_to_calibrated']=np.linalg.inv(image_rotation).tolist()
        self.assertAlmostEqual(replay(packet,calibration)['points'][0]['result']['optical_m'],3)

    def test_shared_parity(self):
        data=json.loads(Path('tests/he006_geometry_cases.json').read_text())
        for case in data['cases']:
            with self.subTest(case=case['id']):
                r=case['input']; expected=case['expected']
                if case['kind']=='ground':
                    out=ground_depth(r)
                    self.assertEqual(out['status'],expected['status']); self.assertEqual(out['reason'],expected['reason'])
                    for field in ('optical_m','ray_m','horizontal_m','bounds_m'):
                        if expected[field] is not None: np.testing.assert_allclose(out[field],expected[field],atol=1e-6,rtol=0)
                elif case['kind']=='slerp': np.testing.assert_allclose(slerp(r['a'],r['b'],r['t']),expected,atol=1e-6,rtol=0)
                elif case['kind']=='warp': np.testing.assert_allclose(rotation_warp(r['k1'],r['k2'],r['q1'],r['q2'],r['pixel'])['pixel'],expected,atol=1e-6,rtol=0)
                else: np.testing.assert_allclose(map_pixel(r['matrix'],r['pixel']),expected,atol=1e-6,rtol=0)
        for case in data['alignment']:
            buffer=IMUBuffer(); lease=buffer.start()
            for t in case['times']: buffer.append(sample(t,case['uncertainty']),lease)
            self.assertEqual(buffer.at(case['query'],case['base'],case['clock'])['status'],case['expected'])

    def test_analytic_three_distances_and_interval_coverage(self):
        r=dict(k=[500,500,320,240],gravity=[0,1,0],pixel=[420,440],height=1.2,bounds=[.02,2,2,1,1,.5,.5,.01,.002,.2],
               contact=True,calibrated=True,transform_valid=True,rectified=True,imu_valid=True,sync='HELD')
        out=ground_depth(r)
        self.assertAlmostEqual(out['optical_m'],3)
        self.assertAlmostEqual(out['ray_m'],math.sqrt(10.8))
        self.assertAlmostEqual(out['horizontal_m'],math.sqrt(9.36))
        rng=np.random.default_rng(6006)
        for _ in range(512):
            a=copy.deepcopy(r); e=r['bounds']; offset=rng.uniform(-1,1,10)*e
            a['height']+=offset[0]; a['k']=(np.array(r['k'])+offset[1:5]).tolist()
            a['pixel']=(np.array(r['pixel'])+offset[5:7]).tolist()
            angle=rng.uniform(-1,1)*(e[7]+e[8]*e[9]); axis=rng.normal(size=3); axis/=np.linalg.norm(axis)
            a['gravity']=(rotation(np.r_[math.cos(angle/2),axis*math.sin(angle/2)])@np.array(r['gravity'])).tolist()
            a['bounds']=[0]*10; value=ground_depth(a)['optical_m']
            self.assertLessEqual(out['bounds_m'][0],value); self.assertGreaterEqual(out['bounds_m'][1],value)

    def test_lifecycle_reordering_overflow_and_delayed_leases(self):
        b=IMUBuffer(capacity=3); first=b.start(); self.assertEqual(first,b.start())
        for i in range(8): self.assertTrue(b.append(sample(i*.02),first))
        self.assertEqual(len(b.samples),3); self.assertEqual(b.overflow,5)
        self.assertFalse(b.append(sample(.14),first))
        self.assertFalse(b.append(sample(.01),first)); self.assertFalse(b.samples)
        self.assertFalse(b.append(sample(.16),first))
        b.stop(); lease=b.start(); self.assertFalse(b.append(sample(.2),first))
        self.assertTrue(b.append(sample(.2),lease)); b.stop()
        self.assertEqual(b.at(.2,'SIM',True)['status'],'UNAVAILABLE')
        for i in range(100):
            b.stop(); lease=b.start(); self.assertTrue(b.append(sample(1+i*.02),lease)); self.assertFalse(b.append(sample(1+i*.02),first))
        foreign=IMUSample(4,(1,0,0,0),(0,0,-9.80665),None,None,'OTHER','SIM','SIMULATED',.001)
        self.assertFalse(b.append(foreign,lease)); self.assertFalse(b.samples)

    def test_invalid_data_unknown_uncertainty_and_slow_worker(self):
        b=IMUBuffer(); lease=b.start()
        for bad in (float('nan'),float('inf'),-1): self.assertFalse(b.append(sample(bad),lease))
        lease=b.start()
        for field,bad in [('quaternion',(float('nan'),0,0,1)),('gravity_down_m_s2',(0,float('inf'),0)),('angular_velocity_rad_s',(float('nan'),0,0))]:
            row=sample(0); object.__setattr__(row,field,bad)
            self.assertFalse(b.append(row,lease)); lease=b.start()
        self.assertTrue(b.append(sample(1,None),lease)); self.assertEqual(b.at(1,'SIM',True)['status'],'UNSYNCED')
        self.assertEqual(b.at(1,'SIM',True,None)['status'],'UNSYNCED')
        b.stop(); lease=b.start()
        for i in range(300): b.append(sample(2+i*.02),lease)
        self.assertEqual(b.at(2,'SIM',True)['status'],'UNAVAILABLE')
        self.assertEqual(b.at(9,'SIM',True)['status'],'STALE')

    def test_rotation_homography_and_translation_limit(self):
        k=[500,500,320,240]; p=[420,300]; q=[math.cos(.1),0,math.sin(.1),0]
        warped=rotation_warp(k,k,[1,0,0,0],q,p)['pixel']
        r=np.linalg.inv(np.array([[500,0,320],[0,500,240],[0,0,1]]))@np.r_[p,1]
        point=rotation(q).T@(r*4)
        expected=[500*point[0]/point[2]+320,500*point[1]/point[2]+240]
        np.testing.assert_allclose(warped,expected,atol=1e-9)
        # Translation of 0.1m at Z=2m creates a 25px residual; rotation-only cannot remove it.
        static=rotation_warp(k,k,[1,0,0,0],[1,0,0,0],p)['pixel']
        self.assertAlmostEqual(abs(static[0]-(p[0]-25)),25)


if __name__=='__main__': unittest.main()
