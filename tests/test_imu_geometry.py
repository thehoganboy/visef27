import copy
import json
import math
from pathlib import Path
import unittest
import numpy as np
from imu_geometry import IMUSample,IMUBuffer,ground_depth,rotation,slerp,rotation_warp,map_pixel,interpolation_bound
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
        calibration.update(angular_rate_bound_rad_s=.2,angular_rate_bound_basis='SIMULATED static trajectory; exact speed 0')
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

    def test_path_bound_coverage_and_separate_budgets(self):
        data=json.loads(Path('tests/he006_geometry_cases.json').read_text())
        for c in data['motion_bounds']:
            actual=interpolation_bound(c['a'],c['b'],c['gap'],c['age'],c['rate'])
            if c['expected'] is None: self.assertIsNone(actual)
            else: self.assertAlmostEqual(actual,c['expected'],places=10)
        for bad in (None,-1,float('nan'),float('inf')):
            self.assertIsNone(interpolation_bound([1,0,0,0],[1,0,0,0],.02,.01,bad))
        b=IMUBuffer(); lease=b.start()
        for t in (1,1.02): b.append(sample(t,0),lease)
        self.assertEqual(b.at(1,'SIM',True,0,1)['interpolation_bound_rad'],0)
        self.assertAlmostEqual(b.at(1.01,'SIM',True,0,1)['interpolation_bound_rad'],.01)
        held=b.at(1.03,'SIM',True,0,1)
        self.assertEqual(held['timing_bound_s'],0)
        self.assertAlmostEqual(held['interpolation_bound_rad'],.01)
        self.assertIsNone(b.at(1.01,'SIM',True,0)['interpolation_bound_rad'])
        # Piecewise variable signed angular velocity, including reversals and
        # identical endpoints. Every segment obeys |omega|<=W; no SLERP assumption.
        rng=np.random.default_rng(60061)
        for trial in range(512):
            rates=rng.uniform(-3,3,20)
            if trial%2==0: rates[10:]=-rates[:10][::-1]
            angles=np.r_[0,np.cumsum(rates*.001)]
            q1=[math.cos(angles[-1]/2),math.sin(angles[-1]/2),0,0]
            for i in range(21):
                u=i/20; bound=interpolation_bound([1,0,0,0],q1,.02,u*.02,3)
                self.assertLessEqual(abs(angles[i]-u*angles[-1]),bound+1e-12)

    def test_atomic_capture_concurrent_lifecycle(self):
        import concurrent.futures
        b=IMUBuffer(); captures=[]
        def reset():
            for _ in range(100):
                b.stop(); lease=b.start(); b.append(sample(float(lease),0),lease)
                b.append(sample(float('nan')),lease)  # sensor fault invalidates epoch
                lease=b.start(); b.append(sample(float(lease),0),lease)
        def read():
            local=[]
            for _ in range(300): local.append(b.capture(0,'SIM',True,0,1))
            return local
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futures=[pool.submit(reset)]+[pool.submit(read) for _ in range(3)]
            futures[0].result()
            for future in futures[1:]: captures+=future.result()
        for capture in captures:
            self.assertEqual(capture['generation'],capture['alignment']['generation'])
            for s in capture['samples']: self.assertEqual(s.timestamp,capture['generation'])
        frozen=b.capture(float(b.generation),'SIM',True,0,1); b.stop()
        self.assertTrue(frozen['samples']); self.assertIsNotNone(frozen['alignment']['quaternion'])

    def test_noncommuting_paths_cover_ground_truth(self):
        rng=np.random.default_rng(60062)
        def multiply(a,b):
            return np.r_[a[0]*b[0]-a[1:]@b[1:],a[0]*b[1:]+b[0]*a[1:]+np.cross(a[1:],b[1:])]
        base=np.array([math.sqrt(.5),-math.sqrt(.5),0,0])
        for _ in range(512):
            poses=[base]
            for step in range(20):
                axis=rng.normal(size=3); axis/=np.linalg.norm(axis)
                angle=rng.uniform(-3,3)*.001
                poses.append(multiply(poses[-1],np.r_[math.cos(angle/2),axis*math.sin(angle/2)]))
            nominal=slerp(poses[0],poses[-1],.5)
            bound=interpolation_bound(poses[0],poses[-1],.02,.01,3)
            distance=2*math.acos(min(1.,abs(float(nominal@poses[10]))))
            self.assertLessEqual(distance,bound+1e-10)
            request=dict(k=[500,500,320,240],pixel=[420,440],height=1.2,bounds=[0]*10,
                gravity=(rotation(nominal).T@np.array([0,0,-1])).tolist(),contact=True,calibrated=True,
                transform_valid=True,rectified=True,imu_valid=True,sync='INTERPOLATED')
            request['bounds'][7]=bound
            estimate=ground_depth(request)
            request['gravity']=(rotation(poses[10]).T@np.array([0,0,-1])).tolist(); request['bounds']=[0]*10
            truth=ground_depth(request)['optical_m']
            self.assertEqual(estimate['status'],'VALID_RESEARCH')
            self.assertLessEqual(estimate['bounds_m'][0],truth+1e-10)
            self.assertGreaterEqual(estimate['bounds_m'][1],truth-1e-10)

    def test_replay_missing_bounds_epoch_and_horizon(self):
        directory=Path('reports/HE-006/blender-cases/static-1.2-0')
        packet=json.loads((directory/'capture.json').read_text()); cal=json.loads((directory/'calibration.json').read_text())
        self.assertEqual(replay(packet,cal)['geometry_coverage'],0)
        cal.update(angular_rate_bound_rad_s=1,angular_rate_bound_basis='SIMULATED trajectory upper bound')
        self.assertEqual(replay(packet,cal)['geometry_coverage'],1)
        cal['angular_rate_bound_rad_s']=100
        self.assertEqual(replay(packet,cal)['points'][0]['result']['status'],'UNKNOWN')
        for bad in (None,-1,float('inf'),float('nan')):
            cal['angular_rate_bound_rad_s']=bad
            self.assertEqual(replay(packet,cal)['geometry_coverage'],0)
        cal['angular_rate_bound_rad_s']=1
        packet.update(data_kind='NATIVE_SENSOR_CAPTURE_UNVALIDATED',camera_source_ns=int(packet['camera_source_s']*1e9),camera={'timestamp_source':'API_REALTIME_DECLARED'})
        for s in packet['imu_samples']: s['timebase']='ANDROID_ELAPSED_REALTIME'
        self.assertFalse(replay(packet,cal)['capture_consistent'])
        packet.update(generation=1,imu_generation=1,sample_generation=2,capture_consistency='ATOMIC_IMU_EPOCH')
        self.assertEqual(replay(packet,cal)['geometry_coverage'],0)
        packet['sample_generation']=1
        for s in packet['imu_samples']: s['generation']=1
        self.assertEqual(replay(packet,cal)['geometry_coverage'],1)
        packet['imu_samples'][0]['generation']=2
        self.assertEqual(replay(packet,cal)['geometry_coverage'],0)
        rotating=Path('reports/HE-006/blender-cases/rotation-0')
        packet=json.loads((rotating/'capture.json').read_text()); cal=json.loads((rotating/'calibration.json').read_text())
        cal.update(angular_rate_bound_rad_s=0,angular_rate_bound_basis='Deliberately contradictory assumption')
        cal['bounds'][7]=0
        result=replay(packet,cal)
        self.assertEqual(result['angular_rate_bound_status'],'CONTRADICTED_BY_ENDPOINTS')
        self.assertEqual(result['geometry_coverage'],0)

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
