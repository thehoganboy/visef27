import unittest
from unittest.mock import patch
from pathlib import Path
import tempfile
import numpy as np
import cv2
import json
from types import SimpleNamespace
from near_range_geometry import ray_to_optical,geometry_partition
from benchmark_model_selection import choose,evaluate,verify_runtime_thresholds
from research_depth_models import ResearchAdapter
from calibration_methods import predict,legacy
from depth_baseline import project_disparity
from validate_near_capture import validate
from model_integrity import sha256


class ModelSelectionTests(unittest.TestCase):
    def test_shared_pixel_comparison_preserves_own_coverage_and_cache_integrity(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); image=root/'rgb.png'; depth=root/'depth.npy'; cache=root/'cache'; cache.mkdir()
            cv2.imwrite(str(image),np.zeros((8,8,3),np.uint8))
            gt=np.full((8,8),40.); gt[0,0]=500; np.save(depth,gt)
            row=dict(rgb=str(image),depth=str(depth),unit='cm',group='fixture',rgb_sha256=sha256(image),depth_sha256=sha256(depth))
            class Fake:
                def __init__(self,name): self.identity=name; self.calls=0
                def infer(self,image):
                    self.calls+=1; prediction=np.full((8,8),50.)
                    if self.identity=='B0': prediction[1,1]=np.nan
                    return SimpleNamespace(depth_cm=prediction,clipped_near=np.zeros((8,8),bool),clipped_far=np.zeros((8,8),bool),latency_ms={'total':1.})
            models={n:Fake(n) for n in ('B0','C1')}
            result=evaluate([row],models,cache)
            self.assertEqual(result['paired_valid_pixels'],63)
            for value in result['models'].values():
                self.assertEqual(value['full']['paired_pixel_weighted']['n'],63)
                self.assertEqual(value['common_gt_range']['paired_pixel_weighted']['n'],62)
            self.assertLess(result['models']['B0']['full']['own_validity']['valid_rate'],1)
            self.assertEqual(result['models']['C1']['full']['own_validity']['valid_rate'],1)
            evaluate([row],models,cache)
            self.assertEqual([m.calls for m in models.values()],[1,1])
            next(cache.glob('*.npz')).write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError,'Corrupt prediction cache'): evaluate([row],models,cache)

    def test_metric_output_never_uses_legacy_projection(self):
        import torch
        class FakeMetric:
            def image2tensor(self,image,size): return torch.zeros((1,3,14,14)),image.shape[:2]
            def __call__(self,tensor): return torch.full((1,14,14),.25)
        adapter=object.__new__(ResearchAdapter)
        adapter.model_id='C1'; adapter.model=FakeMetric(); adapter.torch=torch
        adapter.identity='synthetic-unit-test'; adapter.preprocessing_identity='fixture'
        adapter.spec={'prediction_kind':'DIRECT_METRIC_DEPTH_METERS'}
        with patch('research_depth_models.predict',side_effect=AssertionError('PCHIP applied to metric output')):
            result=adapter.infer(np.zeros((8,12,3),np.uint8))
        np.testing.assert_allclose(result.depth_cm,25)
        self.assertEqual(result.output_geometry,[8,12])
        self.assertTrue(result.validity.all())
        self.assertEqual(result.calibration_status,'UNVERIFIED')

    def test_physical_roi_validation_does_not_create_dense_gt(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); path=root/'image.png'
            cv2.imwrite(str(path),np.zeros((10,12,3),np.uint8))
            row=dict(image='image.png',sha256=sha256(path),scene_id='fixture',geometry_id='box',object_id='box1',
                repetition_id=0,timestamp='synthetic-fixture',device={'fixture':True},lighting='synthetic',
                reference_cm=40,uncertainty_cm=.2,measurement_basis='OPTICAL_AXIS_Z_ROI_REFERENCE',
                camera_reference='fixture optical center',instrument='mock ruler',roi=[2,2,8,8],measured_pixel=[4,4],intrinsics=None)
            records=dict(data_kind='REAL_PHYSICAL_ROI',records=[row])
            result=validate(records,root)
            self.assertEqual(result['status'],'METADATA_VALID')
            self.assertNotIn('depth',result)
            row['reference_cm']=float('nan')
            with self.assertRaises(ValueError): validate(records,root)
            row['reference_cm']=40; row['roi']=[0,0,100,100]
            with self.assertRaises(ValueError): validate(records,root)

    def test_plane_ray_optical_units_and_camera_centers(self):
        u,v=np.meshgrid(np.arange(16)+.5,np.arange(12)+.5)
        ray=.4*np.sqrt(1+((u-8)/12)**2+((v-6)/12)**2)
        np.testing.assert_allclose(ray_to_optical(ray,12,12,8,6),.4,atol=1e-7)
        self.assertGreater(ray[0,0],.4)

    def test_geometry_variants_share_partition(self):
        verify_runtime_thresholds()
        with patch('config.DIST_CRITICAL_CM',39):
            with self.assertRaises(ValueError): verify_runtime_thresholds()
        self.assertEqual(geometry_partition('chair'),geometry_partition('chair'))
        families=('plane','pole','chair','box','table','low','overhead','corridor')
        self.assertEqual({geometry_partition(f) for f in families},{'calibration','validation','test'})
        rows=[dict(group=str(i//3),rgb_sha256=str(i)) for i in range(30)]
        selected=choose(rows,5,True)
        self.assertEqual(selected,choose(rows,5,True))
        self.assertEqual(len({r['group'] for r in selected}),5)
        self.assertEqual(choose(rows,5,False),choose(rows,5,False))

    def test_bad_checkpoint_rejected_before_loading_framework(self):
        with self.assertRaisesRegex(ValueError,'Candidate unavailable'):
            ResearchAdapter('C2')
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'bad.pth'; path.write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError,'checksum'):
                ResearchAdapter('C1',path,directory)

    def test_baseline_projection_identical_to_existing_runtime(self):
        raw=np.r_[np.nan,np.inf,0,-1,np.linspace(1,3000,1000)]
        actual=predict(legacy(),raw)
        expected=project_disparity(raw)
        for a,b in zip(actual,expected): np.testing.assert_allclose(a,b,equal_nan=True)


if __name__=='__main__': unittest.main()
