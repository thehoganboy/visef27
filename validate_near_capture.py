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
    if index.get('session_manifest'):
        from physical_capture import validate_session, safe_path
        manifest_path=safe_path(root,index['session_manifest'])
        session=validate_session(manifest_path.parent)
        samples={s['sample_id']:s for s in session['samples']}
        if index.get('session_manifest_sha256') is not None and index['session_manifest_sha256']!=sha256(manifest_path):raise ValueError('Index/session manifest mismatch')
        if not index['records'] and index.get('session_manifest_sha256')!=sha256(manifest_path):raise ValueError('Empty index requires session manifest identity')
        if index['data_kind']=='REAL_PHYSICAL_ROI' and (session['data_kind']=='SYNTHETIC_CAPTURE' or session['device']['kind']!='PHYSICAL_PHONE'):raise ValueError('Nonphysical capture relabelled as physical')
    for row in index['records']:
        path=(root/row['image']).resolve()
        if not path.is_relative_to(root) or sha256(path)!=row['sha256']: raise ValueError('Invalid image identity')
        image=cv2.imread(str(path))
        if image is None: raise ValueError('Unreadable capture')
        x0,y0,x1,y1=row['roi']; h,w=image.shape[:2]; x,y=row['measured_pixel']
        if not (0<=x0<x1<=w and 0<=y0<y1<=h and x0<=x<x1 and y0<=y<y1): raise ValueError('ROI/reference point out of bounds')
        if not all(math.isfinite(row[k]) for k in ('reference_cm','uncertainty_cm')): raise ValueError('Nonfinite measurement')
        if row['uncertainty_cm']>=row['reference_cm']:raise ValueError('Measurement uncertainty includes nonpositive Z')
        if index.get('session_manifest'):
            s=samples[row['sample_id']]
            if s['status']!='COMPLETE' or row['session_id']!=session['session_id'] or row['session_manifest_sha256']!=sha256(manifest_path):raise ValueError('Annotation/session mismatch')
            rgb=next(x for x in s['artifacts'] if x['role']=='rgb')
            if (row['frame_id'],row['generation_id'],row['image'],row['sha256'])!=(s['frame_id'],s['generation_id'],rgb['path'],rgb['sha256']):raise ValueError('Annotation frame mismatch')
            if index['data_kind']=='REAL_PHYSICAL_ROI' and (session['data_kind']=='SYNTHETIC_CAPTURE' or session['device']['kind']!='PHYSICAL_PHONE'):raise ValueError('Nonphysical capture relabelled as physical')
        group=groups.setdefault(row['sha256'],row['geometry_id'])
        if group!=row['geometry_id']: raise ValueError('Duplicate image assigned to different geometry')
    return dict(status='METADATA_VALID',records=len(index['records']),data_kind=index['data_kind'],
                note='Measurement accuracy not certified; no dense GT created')


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--index',type=Path,required=True); p.add_argument('--root',type=Path,required=True)
    a=p.parse_args(); print(json.dumps(validate(json.loads(a.index.read_text()),a.root),indent=2))


if __name__=='__main__': main()
