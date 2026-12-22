"""HE-009 measured-ROI B0 evaluation. Never fits calibration or makes dense GT.

Missing physical data emits NOT_RUN; synthetic inputs remain labelled synthetic.
"""
import argparse
import json
import math
from pathlib import Path
import platform
import time
import cv2
import numpy as np
from physical_capture import digest,safe_path
from validate_near_capture import validate
from research_depth_models import ResearchAdapter


def grouped_split(records):
    # Connected scene OR geometry identities, not a concatenation that leaks setups.
    parent=list(range(len(records)))
    def find(i):
        while parent[i]!=i:parent[i]=parent[parent[i]];i=parent[i]
        return i
    seen={}
    for i,r in enumerate(records):
        for key in [('scene',r['scene_id']),('geometry',r['geometry_id']),('content',r['sha256'])]:
            if key in seen:parent[find(i)]=find(seen[key])
            seen[key]=i
    components=sorted({find(i) for i in range(len(records))})
    if len(components)<2:return ['UNSPLIT']*len(records),'UNVERIFIED: fewer than two independent scene/geometry groups'
    calibration=set(components[:max(1,len(components)//5)])
    return ['CALIBRATION_RESERVED_NOT_FITTED' if find(i) in calibration else 'HELD_OUT' for i in range(len(records))],'SCENE_GEOMETRY_CONTENT_DISJOINT'


def metrics(rows):
    good=[r for r in rows if r['prediction_cm'] is not None];e=np.array([r['signed_error_cm'] for r in good],float)
    return dict(samples=len(rows),valid=len(good),coverage=len(good)/len(rows) if rows else None,
        invalid_prediction_rate=1-len(good)/len(rows) if rows else None,
        mae_cm=float(np.mean(abs(e))) if len(e) else None,rmse_cm=float(np.sqrt(np.mean(e*e))) if len(e) else None,
        median_absolute_error_cm=float(np.median(abs(e))) if len(e) else None,bias_cm=float(np.mean(e)) if len(e) else None,
        underestimation=int(sum(v<0 for v in e)),overestimation=int(sum(v>0 for v in e)),
        near_as_far=sum(r['reference_cm']<=40 and r['prediction_cm']>40 for r in good),
        near_as_far_definition='reference <=40 cm, predicted >40 cm; descriptive, no safety threshold changed',
        gt_uncertainty_not_subtracted_from_prediction_error=True)


class OrientationUnavailable(ValueError):
    pass


def frame_evidence(index,root):
    """Linked, hashed capture evidence wins over editable annotation metadata."""
    if not index.get('session_manifest'):return None
    manifest=safe_path(root,index['session_manifest'])
    session=json.loads(manifest.read_text())
    result={}
    for s in session['samples']:
        if s['status']!='COMPLETE':continue
        artifact=next(a for a in s['artifacts'] if a['role']=='evidence')
        result[s['sample_id']]=json.loads(safe_path(manifest.parent,artifact['path']).read_text())
    return result


def frame_rotation(row,evidence):
    metadata=evidence.get('image') if evidence is not None else row.get('image_metadata')
    if not isinstance(metadata,dict):raise OrientationUnavailable('No frame image orientation metadata')
    up=metadata.get('orientation')=='buffer up; camera connection orientation recorded'
    if 'rotation_degrees' in metadata:
        rotation=metadata['rotation_degrees']
        if isinstance(rotation,bool) or not isinstance(rotation,(int,float)) or rotation not in (0,90,180,270):
            raise OrientationUnavailable('Invalid frame rotation_degrees')
        if up and rotation!=0:raise OrientationUnavailable('Conflicting delivered-buffer up and rotation metadata')
        return int(rotation),'FRAME_ROTATION_DEGREES'
    # iOS physicalInference uses Vision orientation .up on this already oriented
    # delivered buffer. Its connection orientation is not another image rotation.
    if up:return 0,'IOS_DELIVERED_BUFFER_UP_VISION_UP'
    raise OrientationUnavailable('No explicit supported frame orientation; not inferred from dimensions/device')


def no_inference_report(index,reason,rows=None):
    return dict(status='NO_VALID_MEASUREMENTS' if not index['records'] else 'NOT_RUN',reason=reason,
        data_kind=index['data_kind'],backend='DESKTOP_PYTHON_B0',calibration_status='UNVERIFIED',
        measured_records=len(index['records']),rows=rows or [],inference_attempts=0,
        unavailable_records=index.get('unavailable_records',[]))


def evaluate(index,root,adapter=None,*,adapter_factory=None):
    validate(index,root)
    if not index['records']:return no_inference_report(index,'No confirmed measured ROI records')
    split,status=grouped_split(index['records']);rows=[];attempts=0;usable=0;model_error=None
    evidence_by_sample=frame_evidence(index,root)
    for r,part in zip(index['records'],split):
        result=dict(sample_id=r.get('sample_id'),image=r['image'],scene=r['scene_id'],geometry=r['geometry_id'],
            object=r['object_id'],lighting=r['lighting'],device=json.dumps(r['device'],sort_keys=True),split=part,
            reference_cm=r['reference_cm'],measurement_bound_cm=r['uncertainty_cm'],prediction_cm=None,signed_error_cm=None,
            inference_status='NOT_RUN')
        try:
            evidence=evidence_by_sample[r['sample_id']] if evidence_by_sample is not None else None
            rotation,basis=frame_rotation(r,evidence);usable+=1
            image=cv2.imread(str(Path(root)/r['image']))
            oriented=np.ascontiguousarray(np.rot90(image,-rotation//90))
            result.update(rotation_degrees=rotation,orientation_basis=basis,
                orientation_source='HASHED_SESSION_EVIDENCE' if evidence is not None else 'EXPLICIT_INDEX_IMAGE_METADATA',
                original_rgb_size=list(image.shape[1::-1]),oriented_inference_size=list(oriented.shape[1::-1]),
                prediction_coordinates='INVERSE_ROTATED_TO_ORIGINAL_RGB_NO_RESAMPLING')
            if evidence is not None:result['capture_inference']=evidence.get('inference',{})
            if adapter is None:
                if model_error is not None:raise RuntimeError(model_error)
                try:adapter=(adapter_factory or (lambda:ResearchAdapter('B0')))()
                except Exception as exc:model_error=type(exc).__name__+': '+str(exc);raise
            attempts+=1;result['inference_status']='ATTEMPTED'
            pred=adapter.infer(oriented)
            if pred.measurement_basis!='OPTICAL_AXIS_DEPTH':raise ValueError('Prediction measurement basis differs from optical Z')
            if pred.depth_cm.shape!=oriented.shape[:2] or pred.validity.shape!=oriented.shape[:2]:raise ValueError('Prediction must map to oriented input geometry')
            depth=np.rot90(pred.depth_cm,rotation//90);mask=np.rot90(pred.validity,rotation//90)
            x0,y0,x1,y1=map(int,r['roi']);roi=depth[y0:y1,x0:x1];valid=mask[y0:y1,x0:x1]&np.isfinite(roi)&(roi>0)
            result['inference_status']='AVAILABLE'
            result['roi_pixel_coverage']=float(np.mean(valid));result['latency_ms']=pred.latency_ms
            if valid.any():
                estimate=float(np.median(roi[valid]));error=estimate-r['reference_cm']
                result.update(prediction_cm=estimate,signed_error_cm=error,
                    exceeds_measurement_bound=abs(error)>r['uncertainty_cm'],
                    signed_error_interval_cm=[error-r['uncertainty_cm'],error+r['uncertainty_cm']])
            else:result['error']='NO_VALID_ROI_PREDICTION'
        except Exception as exc:result['error']=type(exc).__name__+': '+str(exc)
        result['range_bin']='<=40' if r['reference_cm']<=40 else '40-80' if r['reference_cm']<=80 else '80-150' if r['reference_cm']<=150 else '>150'
        rows.append(result)
    if not attempts:return no_inference_report(index,'NO_USABLE_FRAME_ORIENTATION' if not usable else 'MODEL_UNAVAILABLE',rows)
    groups={key:{value:metrics([r for r in rows if r[key]==value]) for value in sorted({r[key] for r in rows})} for key in ('scene','object','lighting','device','range_bin','split')}
    latency={}
    for stage in ('preprocess','inference','postprocess','total'):
        values=[r['latency_ms'][stage] for r in rows if stage in r.get('latency_ms',{})]
        latency[stage]={q:float(np.percentile(values,p)) if values else None for q,p in [('p50',50),('p95',95),('p99',99)]}
    return dict(status='COMPLETED',data_kind=index['data_kind'],backend='DESKTOP_PYTHON_B0',calibration_status='UNVERIFIED',
        interpretation='ROI median vs measured scalar only; not native phone inference or dense accuracy',split_status=status,
        model_identity=adapter.identity,summary=metrics(rows),by_group=groups,rows=rows,latency_ms=latency,
        inference_attempts=attempts,orientation_coverage=usable/len(rows),
        availability=dict(capture_samples=index.get('capture_samples'),complete_captures=index.get('complete_captures'),
            measured_samples=len({r.get('sample_id',r['image']) for r in index['records']}),
            complete_capture_fraction=index.get('complete_captures',0)/index['capture_samples'] if index.get('capture_samples') else None,
            measurement_fraction=len({r.get('sample_id',r['image']) for r in index['records']})/index['capture_samples'] if index.get('capture_samples') else None,
            prediction_coverage_denominator='Measured ROI records only; capture/measurement failures reported separately, not detector/model misses'),
        unavailable_records=index.get('unavailable_records',[]),measurement_error='Reported independently as bound; no calibration fitting')


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--index',type=Path);p.add_argument('--root',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if a.output.exists():raise FileExistsError('Choose a new report path')
    if a.index is None or not a.index.exists():report=dict(status='NOT_RUN',reason='No physical dataset/annotation index supplied',data_kind='NONE')
    else:
        index=json.loads(a.index.read_text());validate(index,a.root)
        # No model initialization or inference when there are no measured records
        # (or no usable frame orientation). Existing B0 integrity/M0 gates remain.
        report=evaluate(index,a.root);report['index_sha256']=digest(a.index)
    report['host']=dict(system=platform.platform(),python=platform.python_version())
    encoded=json.dumps(report,indent=2,allow_nan=False)
    with a.output.open('x',encoding='utf-8') as f:f.write(encoded+'\n')
    print(report['status'])


if __name__=='__main__':main()
