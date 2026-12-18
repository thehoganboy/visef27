import unittest
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
import numpy as np
import cv2
from calibration_methods import fit, predict, legacy, decreasing
from calibration_evaluation import Errors
from calibrate_depth import split
import calibrate_depth


class CalibrationTests(unittest.TestCase):
    def test_weighted_isotonic_pooling_and_noisy_monotonic_fit(self):
        np.testing.assert_allclose(decreasing([5,6,3],[2,1,1]),[16/3,16/3,3])
        generator = np.random.default_rng(4004)
        raw = np.linspace(100,1000,2000)
        noisy = np.maximum(1,100000/raw+generator.normal(0,20,len(raw)))
        artifact = fit(raw,noisy,'M2',32)
        low,high = artifact['raw_support']
        prediction = predict(artifact,np.linspace(low,high,10000))[0]
        self.assertTrue(np.all(np.isfinite(prediction) & (prediction>0)))
        self.assertTrue(np.all(np.diff(prediction)<=1e-10))

    def test_raw_cache_checksum_and_model_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image, depth = root/'rgb.png',root/'depth.npy'
            cv2.imwrite(str(image),np.zeros((4,4,3),np.uint8))
            np.save(depth,np.ones((4,4),np.float32))
            row = dict(rgb=image,depth=depth,unit='m',rgb_sha256='synthetic')
            class FakeModel:
                spec = {'sha256':calibrate_depth.MODEL_SHA,'preprocessing':{'fixture':True}}
                calls = 0
                def __init__(self, model): pass
                def infer(self, image):
                    self.calls += 1
                    return np.ones((4,4),np.float32)
            with patch.object(calibrate_depth,'ResearchDepthModel',FakeModel):
                frames = calibrate_depth.Frames(root/'cache')
                frames.read(row)
                frames.read(row)
                self.assertEqual(frames.model.calls,1)
                next((root/'cache').glob('*.npy')).write_bytes(b'corrupt')
                with self.assertRaisesRegex(ValueError,'Corrupt raw inference cache'):
                    frames.read(row)

    def test_synthetic_full_pipeline_freezes_before_test(self):
        # Mathematical fixture only: never included in real-data result files.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows = []
            raw = np.linspace(100,1000,400).reshape(20,20)
            for i in range(10):
                depth = root/f'{i}.npy'
                np.save(depth,100/(.002*raw+.1))
                rows.append(dict(rgb=root/f'{i}.png',depth=depth,unit='cm',group=str(i),
                                 rgb_sha256=str(i),depth_sha256=str(i)))
            parts = split(rows)
            output = root/'experiment'
            class FakeFrames:
                def __init__(self, cache):
                    self.model = type('Model',(),{'spec':{'preprocessing':{'fixture':True}}})()
                def read(self, row):
                    if row in parts['test']:
                        self_lock = json.loads((output/'selection-lock.json').read_text())
                        assert self_lock['selected']
                    return raw,np.load(row['depth'])
            arguments = ['calibrate_depth.py','--root',str(root),'--index',str(root/'unused.csv'),
                         '--output',str(output),'--cache',str(root/'cache')]
            with patch('sys.argv',arguments),patch.object(calibrate_depth,'load_pairs',return_value=rows),patch.object(calibrate_depth,'Frames',FakeFrames):
                calibrate_depth.main()
            self.assertEqual(json.loads((output/'results.json').read_text())['status'],'COMPLETED')
            for method in ('M0','M1','M2'):
                artifact = json.loads((output/f'{method}.json').read_text())
                self.assertEqual(artifact['calibration_status'],'UNVERIFIED')
                self.assertIsNone(artifact['verified_metric_range_cm'])

    def test_known_inverse_relation_robust_fit(self):
        raw = np.linspace(100,1000,1000)
        depth = 100/(.002*raw+.1)
        contaminated = depth.copy()
        contaminated[::30] *= 5
        artifact = fit(raw,contaminated,"M1")
        prediction, _, _ = predict(artifact,raw)
        self.assertLess(np.median(abs(prediction-depth)/depth),.03)
        self.assertTrue(np.all(np.diff(prediction)<=0))

    def test_pchip_monotonic_domain_and_invalid(self):
        raw = np.linspace(100,1000,1000)
        for artifact in (legacy(),fit(raw,100000/raw,"M2",16)):
            low, high = artifact["raw_support"]
            prediction, near, far = predict(artifact,np.r_[np.nan,np.inf,0,low-1,low,high,high+1])
            self.assertTrue(np.isnan(prediction[:3]).all())
            self.assertEqual(near.tolist(),[False]*6+[True])
            self.assertEqual(far.tolist(),[False]*3+[True]+[False]*3)
            self.assertTrue(np.all(np.diff(predict(artifact,np.linspace(low,high,1000))[0])<=1e-10))
        with self.assertRaises(ValueError):
            fit(np.ones(100),np.ones(100),"M1")

    def test_three_groups_and_duplicate_content(self):
        rows = [dict(group=str(i),rgb_sha256=str(i),depth_sha256=str(i)) for i in range(20)]
        groups = split(rows)
        self.assertEqual(groups,split(rows))
        memberships = [{r["group"] for r in part} for part in groups.values()]
        self.assertFalse(any(a&b for i,a in enumerate(memberships) for b in memberships[:i]))
        groups["test"][0]["rgb_sha256"] = groups["calibration"][0]["rgb_sha256"]
        with self.assertRaises(ValueError):
            split(rows)

    def test_error_histogram_and_directional_errors(self):
        metric = Errors()
        metric.add(np.array([30.,50.,100.,0,np.nan]),np.array([150.,60.,90.,20.,10.]))
        result = metric.report()
        self.assertEqual(result["near_as_far_rate"],.5)
        self.assertEqual(result["farther_zone_rate"],1/3)
        self.assertEqual(result["positive_error_p95"]["lower_cm"],120)
        self.assertEqual(result["p95_absolute_error"]["upper_cm"],121)


if __name__ == "__main__":
    unittest.main()
