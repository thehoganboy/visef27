"""Optical-axis depth conversion shared by the Blender generator and tests."""
import numpy as np


def ray_to_optical(distance, fx, fy, cx, cy):
    h,w=distance.shape
    u,v=np.meshgrid(np.arange(w)+.5,np.arange(h)+.5)
    factor=np.sqrt(1+((u-cx)/fx)**2+((v-cy)/fy)**2)
    return (distance/factor).astype(np.float32)


def geometry_partition(geometry_id):
    import hashlib
    # Rank the finite geometry inventory so small datasets cannot have an empty test split.
    families=('plane','pole','chair','box','table','low','overhead','corridor')
    ordered=sorted(families,key=lambda g:hashlib.sha256(('5005:'+g).encode()).hexdigest())
    index=ordered.index(geometry_id)
    return 'calibration' if index<4 else 'validation' if index<6 else 'test'
