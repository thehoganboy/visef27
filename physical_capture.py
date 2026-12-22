"""HE-009 session validation/import and measured-ROI annotation primitives.

Native capture is evidence, not verified metric depth. Never constructs dense GT.
"""
import hashlib
import json
import math
from pathlib import Path
import zipfile
import cv2
import jsonschema

SCHEMA=Path(__file__).parent/'models/physical-session.schema.json'


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()


def safe_path(root, name):
    root=Path(root).resolve();p=(root/name).resolve()
    if not p.is_relative_to(root) or p==root or Path(name).is_absolute():
        raise ValueError('Artifact path escapes session')
    return p


def validate_session(root):
    root=Path(root);session=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    jsonschema.validate(session,json.loads(SCHEMA.read_text()))
    ids=set();frames=set();paths=set()
    for s in session['samples']:
        if s['sample_id'] in ids:raise ValueError('Duplicate sample ID')
        ids.add(s['sample_id'])
        if s['status']!='COMPLETE':continue
        key=(s['generation_id'],s['frame_id'])
        if key in frames:raise ValueError('Duplicate capture frame in one epoch')
        frames.add(key)
        roles={}
        for a in s['artifacts']:
            p=safe_path(root,a['path'])
            if a['path'] in paths or a['role'] in roles:raise ValueError('Reused artifact identity')
            paths.add(a['path']);roles[a['role']]=a
            if (a['frame_id'],a['generation_id'])!=(s['frame_id'],s['generation_id']):raise ValueError('Cross-frame artifact')
            if p.stat().st_size!=a['bytes'] or digest(p)!=a['sha256']:raise ValueError('Artifact checksum/size mismatch')
        if not {'rgb','evidence'}<=roles.keys():raise ValueError('Missing same-frame evidence')
        evidence=json.loads(safe_path(root,roles['evidence']['path']).read_text())
        if (evidence['frame_id'],evidence['generation_id'],evidence['session_id'])!=(s['frame_id'],s['generation_id'],session['session_id']):raise ValueError('Evidence frame/epoch mismatch')
        image=cv2.imread(str(safe_path(root,roles['rgb']['path'])))
        if image is None or list(image.shape[1::-1])!=evidence['image']['size']:raise ValueError('RGB geometry mismatch')
        for name in ('camera_timestamp_s','health_monotonic_s'):
            t=evidence.get(name)
            if t is not None and (isinstance(t,bool) or not isinstance(t,(int,float)) or not math.isfinite(t)):raise ValueError('Invalid clock')
        imu=evidence.get('imu',{})
        if imu.get('capture_consistency')=='ATOMIC_IMU_EPOCH':
            epoch=imu['generation']
            if any(imu.get(k)!=epoch for k in ('imu_generation','sample_generation')) or any(x.get('generation')!=epoch for x in imu.get('imu_samples',[])):raise ValueError('Mixed IMU epochs')
        if evidence['inference']['status']=='AVAILABLE':
            if 'raw_disparity' not in roles:raise ValueError('Inference claimed without raw output')
            raw=json.loads(safe_path(root,roles['raw_disparity']['path']).read_text())
            if (raw['frame_id'],raw['generation_id'])!=key[::-1]:raise ValueError('Depth frame mismatch')
            if (not isinstance(raw['width'],int) or not isinstance(raw['height'],int) or raw['width']<=0 or raw['height']<=0
                or len(raw['values'])!=raw['width']*raw['height']):raise ValueError('Invalid raw dimensions')
    return session


def import_session(archive, output):
    output=Path(output);output.mkdir(parents=True,exist_ok=False)
    with zipfile.ZipFile(archive) as z:
        info=z.infolist()
        if len(info)>10000 or sum(x.file_size for x in info)>2*1024**3:raise ValueError('Export too large')
        for f in info:
            p=safe_path(output,f.filename)
            if (f.external_attr>>16)&0o170000==0o120000:raise ValueError('Symlink in export')
            if f.is_dir():p.mkdir(parents=True,exist_ok=True);continue
            p.parent.mkdir(parents=True,exist_ok=True)
            with z.open(f) as src,p.open('xb') as dst:
                import shutil
                shutil.copyfileobj(src,dst)
    return validate_session(output)


def annotate(root, annotations):
    root=Path(root);session=validate_session(root);by={s['sample_id']:s for s in session['samples']}
    records=[];unavailable=[];visited=set()
    for s in session['samples']:
        if s['status']!='COMPLETE':unavailable.append(dict(sample_id=s['sample_id'],reason=s.get('error') or s['status'],capture_status=s['status']))
    for a in annotations:
        s=by[a['sample_id']]
        visited.add(s['sample_id'])
        if s['status']!='COMPLETE':raise ValueError('Cannot annotate incomplete sample')
        art={r['role']:r for r in s['artifacts']};e=json.loads(safe_path(root,art['evidence']['path']).read_text())
        if a.get('status')=='UNMEASURABLE':
            unavailable.append(dict(sample_id=s['sample_id'],reason=a['reason']));continue
        if 'reference_cm' not in a:
            raise ValueError('Explicit measured reference_cm required; capture_hint is not ground truth')
        hint=e.get('capture_hint',{})
        record=dict(image=art['rgb']['path'],sha256=art['rgb']['sha256'],
            scene_id=hint.get('scene_id',''),geometry_id=hint.get('geometry_id',''),object_id=a.get('object_id','target'),
            repetition_id=len(records),timestamp=e.get('arrival_utc',e.get('captured_utc','UNAVAILABLE')),device=session['device'],
            lighting=a.get('lighting',hint.get('lighting','UNMEASURED')),reference_cm=a['reference_cm'],
            uncertainty_cm=a['uncertainty_cm'],measurement_basis=a['measurement_basis'],
            camera_reference=a['camera_reference'],instrument=a['instrument'],roi=a['roi'],measured_pixel=a['measured_pixel'],
            intrinsics=e.get('camera',{}).get('intrinsics'),session_id=session['session_id'],sample_id=s['sample_id'],
            frame_id=s['frame_id'],generation_id=s['generation_id'],session_manifest_sha256=digest(root/'manifest.json'),
            image_metadata=dict(e['image']),reference_source='EXPLICIT_ANNOTATION')
        records.append(record)
    kind='SYNTHETIC_PHYSICAL_ROI' if session['data_kind']=='SYNTHETIC_CAPTURE' else 'REAL_PHYSICAL_ROI' if session['device'].get('kind')=='PHYSICAL_PHONE' else 'EMULATOR_ROI'
    unavailable.extend(dict(sample_id=s['sample_id'],reason='NOT_ANNOTATED') for s in session['samples'] if s['status']=='COMPLETE' and s['sample_id'] not in visited)
    if not session['samples']:unavailable.append(dict(sample_id=None,reason='SESSION_HAS_NO_SAMPLES'))
    index=dict(data_kind=kind,records=records,unavailable_records=unavailable,session_manifest='manifest.json',
        capture_samples=len(session['samples']),complete_captures=sum(s['status']=='COMPLETE' for s in session['samples']),
        session_manifest_sha256=digest(root/'manifest.json'))
    from validate_near_capture import validate
    validate(index,root)
    return index
