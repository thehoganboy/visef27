"""Validate physical ROI metadata; deliberately does not construct dense GT."""
import argparse
import json
import math
from pathlib import Path
import cv2
import jsonschema
from model_integrity import sha256


def validate(index,root):
    schema=json.loads((Path(__file__).parent/'models/near-capture.schema.json').read_text())
    jsonschema.validate(index,schema)
    root=Path(root).resolve()
    groups={}
    for row in index['records']:
        path=(root/row['image']).resolve()
        if not path.is_relative_to(root) or sha256(path)!=row['sha256']: raise ValueError('Invalid image identity')
        image=cv2.imread(str(path))
        if image is None: raise ValueError('Unreadable capture')
        x0,y0,x1,y1=row['roi']; h,w=image.shape[:2]; x,y=row['measured_pixel']
        if not (0<=x0<x1<=w and 0<=y0<y1<=h and x0<=x<x1 and y0<=y<y1): raise ValueError('ROI/reference point out of bounds')
        if not all(math.isfinite(row[k]) for k in ('reference_cm','uncertainty_cm')): raise ValueError('Nonfinite measurement')
        group=groups.setdefault(row['sha256'],row['geometry_id'])
        if group!=row['geometry_id']: raise ValueError('Duplicate image assigned to different geometry')
    return dict(status='METADATA_VALID',records=len(index['records']),data_kind='REAL_PHYSICAL_ROI',
                note='Measurement accuracy not certified; no dense GT created')


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--index',type=Path,required=True); p.add_argument('--root',type=Path,required=True)
    a=p.parse_args(); print(json.dumps(validate(json.loads(a.index.read_text()),a.root),indent=2))


if __name__=='__main__': main()
