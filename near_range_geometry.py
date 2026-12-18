"""Optical-axis depth conversion shared by the Blender generator and tests."""
import numpy as np


def ray_to_optical(distance, fx, fy, cx, cy):
    h,w=distance.shape
    u,v=np.meshgrid(np.arange(w)+.5,np.arange(h)+.5)
    factor=np.sqrt(1+((u-cx)/fx)**2+((v-cy)/fy)**2)
    return (distance/factor).astype(np.float32)


def geometry_partition(geometry_id):
    import hashlib
    bucket=int(hashlib.sha256(('5005:'+geometry_id).encode()).hexdigest()[:8],16)%10
    return 'calibration' if bucket<6 else 'validation' if bucket<8 else 'test'
