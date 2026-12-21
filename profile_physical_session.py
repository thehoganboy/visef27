"""Summarize only measured capture timings; absent device/stages are NOT_RUN."""
import argparse
import json
from pathlib import Path
import numpy as np
from physical_capture import validate_session,safe_path


def profile(root):
    session=validate_session(root);values={}
    for s in session['samples']:
        if 'writer_ms' in s:values.setdefault('writer',[]).append(s['writer_ms'])
        if s['status']!='COMPLETE':continue
        e=json.loads(safe_path(root,next(a['path'] for a in s['artifacts'] if a['role']=='evidence')).read_text())
        for name,v in e.get('timing_ms',{}).items():
            if isinstance(v,(int,float)) and np.isfinite(v):values.setdefault(name,[]).append(v)
        v=e['inference'].get('latency_ms')
        if v is not None:values.setdefault('native_inference_including_backend_prepost',[]).append(v)
    def quantile(v):return {q:float(np.percentile(v,p)) for q,p in [('p50',50),('p95',95),('p99',99)]}
    p=session.get('profile',{});count=p.get('arrival_count',0);first=p.get('first_arrival_s');last=p.get('last_arrival_s')
    fps=(count-1)/(last-first) if first is not None and last is not None and count>1 and last>first else None
    return dict(status='MEASURED_CAPTURE_TIMINGS',device=session['device'],data_kind=session['data_kind'],
        stage_latency_ms={k:quantile(v) for k,v in values.items()},observed_arrival_fps=fps,
        camera_driver_drops=p.get('camera_driver_drops','NOT_INSTRUMENTED'),
        capture_drops=sum(s['status']=='DROPPED' for s in session['samples']),
        incomplete=sum(s['status'] in ('INCOMPLETE','REQUESTED','CANCELLED') for s in session['samples']),
        not_run=[k for k in ('preprocessing','model_inference_only','postprocessing','export') if k not in values],
        note='Captured stage coverage only; samples selected by operator; arrival FPS is over session first/last arrival span including any pauses; unobservable sensor drops are not inferred. No physical device claim for synthetic/emulator.')


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--session',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    result=profile(a.session) if a.session else dict(status='NOT_RUN',reason='No device session supplied')
    with a.output.open('x') as f:json.dump(result,f,indent=2,allow_nan=False)
    print(result['status'])


if __name__=='__main__':main()
