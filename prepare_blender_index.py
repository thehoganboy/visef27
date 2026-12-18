"""Validate geometric exports and build an explicitly SYNTHETIC benchmark index."""
import argparse
import json
from pathlib import Path
import cv2
import numpy as np
from model_integrity import sha256
from near_range_geometry import ray_to_optical,geometry_partition


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--root',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True); a=p.parse_args()
    rows=[]; geometry_groups={}; verification=None
    for path in sorted(a.root.glob('*/metadata.json')):
        m=json.loads(path.read_text()); folder=path.parent
        depth=np.load(folder/'depth.npy',allow_pickle=False); ray=np.load(folder/'ray_distance.npy',allow_pickle=False)
        mask=np.load(folder/'mask.npy',allow_pickle=False); image=cv2.imread(str(folder/'rgb.png'))
        if image is None or image.shape[:2]!=depth.shape or depth.dtype!=np.float32 or mask.shape!=depth.shape:
            raise ValueError('Incomplete or incompatible Blender export')
        actual=ray_to_optical(ray,m['fx'],m['fy'],m['cx'],m['cy'])
        np.testing.assert_allclose(actual,depth,atol=1e-6,equal_nan=True)
        finite=np.isfinite(depth)
        if not np.array_equal(mask>0,finite): raise ValueError('Object mask/depth mismatch')
        if m['partition']=='verification':
            error=float(np.max(abs(depth-.4)))
            if error>2e-5: raise ValueError('40 cm plane verification failed')
            verification=dict(max_error_m=error,ray_corner_m=float(ray[0,0]),optical_corner_m=float(depth[0,0]),
                              rgb_sha256=sha256(folder/'rgb.png'),depth_sha256=sha256(folder/'depth.npy'))
            continue
        visible=int(np.isin(mask,m['target_object_ids']).sum())
        if visible<16 or visible!=m['target_visible_pixels']: raise ValueError('Target visibility failed')
        group=m['geometry_id']; expected=geometry_partition(group)
        if m['partition']!=expected: raise ValueError('Geometry split mismatch')
        geometry_groups.setdefault(group,set()).add(expected)
        rows.append(dict(rgb=str((folder/'rgb.png').resolve()),depth=str((folder/'depth.npy').resolve()),unit='m',group=group,
            partition=expected,scene_id=m['scene_id'],data_kind='SYNTHETIC_GEOMETRY',rgb_sha256=sha256(folder/'rgb.png'),
            depth_sha256=sha256(folder/'depth.npy'),mask_sha256=sha256(folder/'mask.npy'),metadata_sha256=sha256(path)))
    if verification is None or len(rows)!=32: raise ValueError('Expected verified plane and 32 diversity renders')
    a.output.parent.mkdir(parents=True,exist_ok=True)
    a.output.write_text(json.dumps(rows,indent=2)+'\n')
    a.output.with_name('generator-validation.json').write_text(json.dumps(dict(status='PASS',data_kind='SYNTHETIC',images=len(rows),
        geometry_groups={k:sorted(v) for k,v in geometry_groups.items()},plane=verification,source='Blender 4.5.9 CPU Cycles/BVH',
        limitation='Pixel-center geometry GT; RGB uses antialiasing. Thin-object boundary pixels may mix surfaces.'),indent=2)+'\n')


if __name__=='__main__': main()
