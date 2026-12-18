import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import numpy as np

from depth_baseline import Metrics, distance_bins, project_disparity

script = Path(__file__).resolve().parents[1]/'ios/scripts/coreml_artifact.py'
module = importlib.util.spec_from_file_location('coreml_artifact', script)
packaging = importlib.util.module_from_spec(module)
module.loader.exec_module(packaging)


class StreamingTests(unittest.TestCase):
    def test_metrics_match_concatenation(self):
        gt = np.array([[0, 1, 2, np.nan, np.inf, 4], [2, 4, 6, 8, 0, np.nan]])
        prediction = np.array([[5, 1, 2.1, 1, 1, np.inf], [0, 2, 4, np.nan, 1, 0]])
        stream = Metrics()
        for g, p in zip(gt, prediction):
            stream.add(g, p)
        actual = stream.report()
        g, p = gt.flatten(), prediction.flatten()
        eligible = np.isfinite(g) & (g > 0)
        valid = eligible & np.isfinite(p) & (p > 0)
        g, p = g[valid], p[valid]
        np.testing.assert_allclose(
            [actual[k] for k in ('mae_cm','rmse_cm','abs_rel','delta1','valid_rate')],
            [abs(p-g).mean(), np.sqrt(np.mean((p-g)**2)), (abs(p-g)/g).mean(),
             (np.maximum(p/g,g/p)<1.25).mean(), valid.sum()/eligible.sum()], rtol=1e-12, atol=1e-12)
        self.assertEqual(actual['invalid'],3)
        empty = Metrics()
        empty.add([0,np.nan], [2,3])
        self.assertIsNone(empty.report()['mae_cm'])
        self.assertIsNone(empty.report()['valid_rate'])

    def test_clipping_and_zone_boundaries(self):
        raw = np.array([0, 134, 135, 1200, 1201, np.nan, np.inf])
        pred, near, far = project_disparity(raw)
        counter = Metrics()
        counter.add(np.full(len(raw),40), pred, near, far)
        data = counter.report()
        self.assertEqual((data['invalid'],data['clipped_near'],data['clipped_far']), (3,1,1))
        self.assertEqual(data['outside_knot_rate'],.5)
        bins = distance_bins(np.array([0,40,40.1,80,140,200,250]), [40,80,140,200,250])
        self.assertEqual([np.flatnonzero(b).tolist() for b in bins],[[1],[2],[3],[4],[5],[6]])


class PackagingTests(unittest.TestCase):
    def test_exact_files_kind_identity_and_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            artifact = root/'DepthModel.mlmodelc'
            artifact.mkdir()
            weights = artifact/'weights.bin'
            weights.write_bytes(b'fixture')
            metadata = root/'DepthModel.metadata.json'
            spec = dict(sha256='reference',input_shape=[1,3,32,32],preprocessing={'color':'RGB'})
            registry = dict(models={'reference':spec},calibration_version='v1',
                            ios_approved_metadata_sha256={})
            payload = dict(model_id='reference',source_onnx_sha256=spec['sha256'],
                           input_shape=spec['input_shape'],preprocessing=spec['preprocessing'],
                           calibration_version='v1',artifact_kind='mlmodelc',
                           calibration_compatibility='VERIFIED',parity_status='VERIFIED',
                           parity_evidence='synthetic test record',files=packaging.inventory(artifact))
            metadata.write_text(json.dumps(payload))
            with self.assertRaisesRegex(ValueError,'approval'):
                packaging.validate(artifact,metadata,registry)
            registry['ios_approved_metadata_sha256']['mlmodelc'] = packaging.sha256(metadata)
            packaging.validate(artifact,metadata,registry)
            extra = artifact/'extra'
            extra.touch()
            with self.assertRaisesRegex(ValueError,'extra'):
                packaging.validate(artifact,metadata,registry)
            extra.unlink()
            weights.unlink()
            with self.assertRaises(ValueError):
                packaging.validate(artifact,metadata,registry)
            weights.write_bytes(b'corrupted')
            with self.assertRaisesRegex(ValueError,'corrupted'):
                packaging.validate(artifact,metadata,registry)
            weights.write_bytes(b'fixture')
            for key, value in [('artifact_kind','mlpackage'),('calibration_version','v2'),
                               ('parity_status','NOT_RUN'),('input_shape',[1,3,16,16])]:
                changed = copy.copy(payload)
                changed[key] = value
                metadata.write_text(json.dumps(changed))
                registry['ios_approved_metadata_sha256']['mlmodelc'] = packaging.sha256(metadata)
                with self.assertRaises(ValueError):
                    packaging.validate(artifact,metadata,registry)
