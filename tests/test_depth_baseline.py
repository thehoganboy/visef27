import json
import tempfile
import unittest
from pathlib import Path
import numpy as np
from depth_baseline import metrics, split_pairs, load_pairs
from model_integrity import calibration_trust, verify, ResearchDepthModel, sha256, ROOT


class BaselineTests(unittest.TestCase):
    def test_missing_external_data_is_not_substituted(self):
        with self.assertRaises(FileNotFoundError):
            verify('midas_small_160.onnx')

    def test_corrupted_and_missing_model(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root/'models').mkdir()
            manifest = {'models': {'model.onnx': {'bytes': 1, 'sha256': '0'*64}}}
            (root/'models/manifest.json').write_text(json.dumps(manifest))
            with self.assertRaises(FileNotFoundError): verify('model.onnx', root)
            (root/'model.onnx').write_bytes(b'x')
            with self.assertRaises(ValueError): verify('model.onnx', root)

    def test_metrics_exclude_invalid_but_report_coverage(self):
        result = metrics(np.array([100., 100., 0]), np.array([110., np.nan, 50.]))
        self.assertEqual(result['valid_rate'], .5)
        self.assertEqual(result['mae_cm'], 10)
        self.assertEqual(result['rmse_cm'], 10)
        self.assertEqual(result['delta1'], 1)

    def test_group_and_content_leakage(self):
        rows = [dict(group=str(i), rgb_sha256=str(i), depth_sha256=str(i)) for i in range(5)]
        calibration, test, status = split_pairs(rows)
        self.assertFalse({r['group'] for r in calibration} & {r['group'] for r in test})
        rows[1]['rgb_sha256'] = rows[0]['rgb_sha256']
        with self.assertRaises(ValueError): split_pairs(rows)
        self.assertTrue(split_pairs([dict(group='')])[2].startswith('UNVERIFIED'))

    def test_real_photo_inference(self):
        import cv2
        image = cv2.imread(str(ROOT/'tests/fixtures/he003/astronaut.png'))
        model = ResearchDepthModel('android/app/src/main/assets/midas_small.onnx')
        self.assertEqual(model.calibration_status, 'UNVERIFIED')
        output = model.infer(image)
        self.assertEqual(output.shape, image.shape[:2])
        self.assertTrue(np.isfinite(output).all())
        self.assertGreater(float(np.std(output)), 0)

    def test_calibration_needs_explicit_matching_version(self):
        approved = dict(calibration_compatibility='VERIFIED', calibration_version='v1')
        self.assertEqual(calibration_trust(approved, 'v1'), 'VERIFIED')
        self.assertEqual(calibration_trust(approved, 'v2'), 'UNVERIFIED')
        self.assertEqual(calibration_trust({'calibration_compatibility':'VERIFIED'}, None), 'UNVERIFIED')

    def test_dataset_loaders_with_explicit_synthetic_fixture(self):
        import cv2
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cv2.imwrite(str(root/'rgb.png'),np.full((8,8,3),100,np.uint8))
            cv2.imwrite(str(root/'depth.png'),np.full((8,8),5000,np.uint16))
            index = root/'pairs.csv'
            index.write_text('rgb,depth,unit,scene\nrgb.png,depth.png,mm,room1\n')
            self.assertEqual(load_pairs(root,'nyu',index)[0]['group'],'room1')
            (root/'rgb.txt').write_text('# timestamps\n1.0 rgb.png\n2.0 rgb.png\n')
            (root/'depth.txt').write_text('1.01 depth.png\n2.1 depth.png\n')
            self.assertEqual(len(load_pairs(root,'tum')),1)
            index.write_text('rgb,depth,unit,scene\nrgb.png,depth.png,guessed,room1\n')
            with self.assertRaises(ValueError): load_pairs(root,'nyu',index)

    def test_external_checksum_corruption(self):
        import onnx
        from onnx import helper, numpy_helper, TensorProto
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            tensor = numpy_helper.from_array(np.ones((2,2),np.float32),'weight')
            graph = helper.make_graph([helper.make_node('Identity',['weight'],['out'])],
                'fixture',[],[helper.make_tensor_value_info('out',TensorProto.FLOAT,[2,2])],[tensor])
            model = helper.make_model(graph)
            onnx.save_model(model,str(root/'model.onnx'),save_as_external_data=True,
                            all_tensors_to_one_file=True,location='weights.data',size_threshold=0)
            (root/'models').mkdir()
            spec = dict(bytes=(root/'model.onnx').stat().st_size,sha256=sha256(root/'model.onnx'),
                        external_data=[dict(path='weights.data',sha256=sha256(root/'weights.data'))])
            (root/'models/manifest.json').write_text(json.dumps({'models':{'model.onnx':spec}}))
            verify('model.onnx',root)
            (root/'weights.data').write_bytes(b'broken')
            with self.assertRaises(ValueError): verify('model.onnx',root)

    def test_official_nyu_conversion_axis_and_scene(self):
        import h5py
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with h5py.File(root/'fixture.mat','w') as f:
                # Synthetic arrays in the official v7.3 axis layout; not experimental data.
                f['images'] = np.zeros((1,3,640,480),np.uint8)
                f['depths'] = np.ones((1,640,480),np.float32)
                scene = f.create_dataset('scene_name',data=np.array([[ord(c)] for c in 'room1'],np.uint16))
                refs = f.create_dataset('scenes',(1,1),dtype=h5py.ref_dtype)
                refs[0,0] = scene.ref
            subprocess.run([sys.executable,str(ROOT/'prepare_nyu.py'),'--mat',str(root/'fixture.mat'),
                            '--output',str(root/'prepared')],check=True)
            rows = load_pairs(root/'prepared','nyu',root/'prepared/pairs.csv')
            self.assertEqual(rows[0]['group'],'room1')
            self.assertEqual(np.load(rows[0]['depth']).shape,(480,640))

    def test_synthetic_fixture_end_to_end_is_labeled(self):
        import cv2
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cv2.imwrite(str(root/'rgb.png'),np.full((8,8,3),100,np.uint8))
            cv2.imwrite(str(root/'depth.png'),np.full((8,8),1000,np.uint16))
            (root/'pairs.csv').write_text('rgb,depth,unit,scene\nrgb.png,depth.png,mm,room1\n')
            result = subprocess.run([sys.executable,str(ROOT/'benchmark_nyu_pipeline.py'),
                '--dataset','nyu','--root',str(root),'--index',str(root/'pairs.csv'),
                '--data-kind','synthetic','--output',str(root/'result.json')],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            report = json.loads((root/'result.json').read_text())
            self.assertEqual(report['data_kind'],'synthetic')
            self.assertEqual(report['status'],'COMPLETED')
            self.assertEqual(report['metrics']['eligible'],64)
            self.assertEqual(report['thresholds_cm'],[40,80,140,200,250])


if __name__ == '__main__': unittest.main()
