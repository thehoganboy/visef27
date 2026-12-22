"""Local HE-009 import/ROI annotation. No network or automatic upload.

GUI: drag a surface-only ROI, then click the physically measured point; Enter accepts.
Headless: --annotations JSON uses the same validator and export path.
"""
import argparse
import json
import math
from pathlib import Path
import cv2
from physical_capture import annotate, import_session, safe_path, validate_session


def confirmed_reference(hint,read=input):
    text=read(f'Measured optical-axis Z cm (hint {hint!r}; blank requires explicit YES): ').strip()
    if text:
        value=float(text)
    else:
        if hint is None or isinstance(hint,bool) or read(f'Confirm independently measured Z = {hint} cm? Type YES: ').strip()!='YES':
            raise ValueError('Measured reference not confirmed')
        value=float(hint)
    if not math.isfinite(value) or value<=0:raise ValueError('Invalid measured optical-axis Z')
    return value


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--session',type=Path,required=True)
    p.add_argument('--import-zip',type=Path);p.add_argument('--annotations',type=Path);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--instrument');p.add_argument('--camera-reference');p.add_argument('--uncertainty-cm',type=float)
    a=p.parse_args()
    session=import_session(a.import_zip,a.session) if a.import_zip else validate_session(a.session)
    if a.output.exists():raise FileExistsError('Annotation index already exists; choose a new output')
    if a.annotations:rows=json.loads(a.annotations.read_text())
    else:
        rows=[]
        for s in session['samples']:
            if s['status']!='COMPLETE':continue
            artifacts={r['role']:r for r in s['artifacts']}
            e=json.loads(safe_path(a.session,artifacts['evidence']['path']).read_text());hint=e.get('capture_hint',{})
            image=cv2.imread(str(safe_path(a.session,artifacts['rgb']['path'])))
            print('Sample:',s['sample_id'],'hint (NOT ground truth):',hint)
            if input('Measured optical-axis surface? [y / Enter = preserve as unmeasurable]: ').lower()!='y':
                rows.append(dict(sample_id=s['sample_id'],status='UNMEASURABLE',reason=input('Reason: ') or 'NOT_MEASURED'));continue
            x,y,w,h=cv2.selectROI('Surface ROI; Enter confirms',image,showCrosshair=True)
            point=[]
            def click(event,px,py,flags,param):
                if event==cv2.EVENT_LBUTTONDOWN:point[:]=[px,py]
            cv2.namedWindow('Measured point; click then Enter');cv2.setMouseCallback('Measured point; click then Enter',click)
            cv2.imshow('Measured point; click then Enter',image)
            while cv2.waitKey(20) not in (13,10,27):pass
            cv2.destroyAllWindows()
            rows.append(dict(sample_id=s['sample_id'],roi=[x,y,x+w,y+h],measured_pixel=point,
                reference_cm=confirmed_reference(hint.get('reference_cm')),
                uncertainty_cm=a.uncertainty_cm if a.uncertainty_cm is not None else float(input('Measurement bound cm: ')),instrument=a.instrument or input('Checked instrument / method: '),
                camera_reference=a.camera_reference or input('Lens optical-center mechanical offset and uncertainty: '),
                measurement_basis='OPTICAL_AXIS_Z_ROI_REFERENCE',object_id=input('Object type [target]: ') or 'target',
                lighting=input(f"Lighting [{hint.get('lighting','UNMEASURED')}]: ") or hint.get('lighting','UNMEASURED')))
    index=annotate(a.session,rows)
    with a.output.open('x',encoding='utf-8') as f:json.dump(index,f,indent=2,allow_nan=False)
    print(json.dumps(dict(status='ANNOTATED',data_kind=index['data_kind'],records=len(index['records']),unavailable=len(index['unavailable_records']))))


if __name__=='__main__':main()
