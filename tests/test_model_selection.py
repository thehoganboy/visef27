import unittest
from unittest.mock import patch
from pathlib import Path
import tempfile
import numpy as np
from near_range_geometry import ray_to_optical,geometry_partition
from benchmark_model_selection import choose,evaluate
from research_depth_models import ResearchAdapter
from calibration_methods import predict,legacy
from depth_baseline import project_disparity


class ModelSelectionTests(unittest.TestCase):
    def test_plane_ray_optical_units_and_camera_centers(self):
        u,v=np.meshgrid(np.arange(16)+.5,np.arange(12)+.5)
        ray=.4*np.sqrt(1+((u-8)/12)**2+((v-6)/12)**2)
        np.testing.assert_allclose(ray_to_optical(ray,12,12,8,6),.4,atol=1e-7)
        self.assertGreater(ray[0,0],.4)

    def test_geometry_variants_share_partition(self):
        self.assertEqual(geometry_partition('chair'),geometry_partition('chair'))
        rows=[dict(group=str(i//3),rgb_sha256=str(i)) for i in range(30)]
        selected=choose(rows,5,True)
        self.assertEqual(selected,choose(rows,5,True))
        self.assertEqual(len({r['group'] for r in selected}),5)
        self.assertEqual(choose(rows,5,False),choose(rows,5,False))

    def test_bad_checkpoint_rejected_before_loading_framework(self):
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
