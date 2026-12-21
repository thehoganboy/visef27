"""Frozen synthetic upstream traces for HE-008; never detector-accuracy evidence."""
import argparse
import json
import math
import random
from pathlib import Path


def obstacle(identity=1,distance=100,ttc='INF',pan=0,proximity=.6,mode='OBJECT',verified=True,motion='NONCLOSING'):
    return dict(id=identity,distance_cm=distance,ttc_s=ttc,pan=pan,proximity=proximity,mode=mode,verified=verified,motion=motion)


def build():
    names=['sustained_verified_warning','warning_to_critical','alternating_priority','earcon_controls',
        'empty_corridor','continuous_approach','multiple_candidates','id_churn','critical_inside_silence',
        'tracking_loss_reappearance','camera_fault_recovery','special_hazards','irregular_fps',
        'backpressure','pause_mute_restart','unknown_motion_degraded','parameter_noise','unverified_calibration','critical_interrupt_stress']
    cases=[]
    for index,name in enumerate(names):
        rng=random.Random(8008+index if index<4 else 18008+index)
        times=[];t=0.0
        while t<6:
            times.append(round(t,9))
            t+=rng.choice([.02,.05,.1,.2]) if name=='irregular_fps' else 1/30
        frames=[]
        for t in times:
            d=[obstacle()];visible=True
            if name=='empty_corridor': d=[] # Unknown free space, never fabricated SAFE.
            elif name in ('warning_to_critical','critical_inside_silence'):
                onset=3 if name=='warning_to_critical' else 1.25
                d=[obstacle(distance=260,ttc=.8,pan=-1,proximity=0,verified=False,motion='CLOSING')] if t>=onset else [obstacle(proximity=.01 if name=='critical_inside_silence' else .6)]
            elif name=='critical_interrupt_stress':
                d=[obstacle(99,260,.8,pan=-1,proximity=0,verified=False,motion='CLOSING')] if int(t/.15)%2 else [obstacle()]
            elif name=='continuous_approach':
                z=max(25,130-18*t);d=[obstacle(distance=z,ttc=z/18,proximity=min(1,(140-z)/100),verified=False,motion='CLOSING')]
            elif name in ('multiple_candidates','alternating_priority'):
                d=[obstacle(1,90+15*math.sin(t*8),pan=-.4),obstacle(2,90-15*math.sin(t*8),pan=.4)]
                if name=='multiple_candidates' and 2<t<3: d.append(obstacle(3,35,.8,pan=1,proximity=1,verified=False,motion='CLOSING'))
                rng.shuffle(d)
            elif name=='id_churn': d=[obstacle(identity=1+int(t*10))]
            elif name=='tracking_loss_reappearance':
                d=[] if 1<=t<2 else [obstacle(1 if t<1 else 2,35,.5,proximity=1,verified=False,motion='CLOSING')]
            elif name=='camera_fault_recovery':
                if 1<=t<2.2: continue
                d=[obstacle(1,35,.5,verified=False,motion='CLOSING')]
            elif name=='special_hazards':
                mode='DROP_OFF_HAZARD' if t<2 else 'OVERHEAD_HAZARD' if t<4 else 'CRITICAL_SATURATED'
                d=[obstacle(-1 if t<2 else -2 if t<4 else -3,None if t<2 or t>=4 else 90,mode=mode,verified=False,motion='UNKNOWN')]
            elif name=='unknown_motion_degraded':
                d=[obstacle(motion='UNKNOWN',verified=False)];visible=not (2<=t<3)
            elif name=='unverified_calibration': d=[obstacle(verified=False)]
            elif name=='parameter_noise':
                d=[dict(obstacle(proximity=.6+.015*math.sin(20*t)),uncertainty=.1 if int(t*20)%2 else .8)]
            frames.append(dict(at=t,source_at=1000+t*1.003,candidates=d,visible=visible))
        cases.append(dict(id=name,split='development' if index<4 else 'held_out',duration_s=6,seed=8008+index if index<4 else 18008+index,
            frames=frames,earcons=[dict(at=.5,kind='FLASH_ON'),dict(at=2.7,kind='FLASH_OFF')] if name=='earcon_controls' else [],
            pause=[[1,2]] if name=='pause_mute_restart' else [],mute=[[3,4]] if name=='pause_mute_restart' else [],
            restart=[4.5] if name=='pause_mute_restart' else [],
            stalled_output=[[1,1.08]] if name=='backpressure' else []))
    # Same persistent competition observed at each rate, with independently fixed timestamps.
    for fps in (5,10,15,30,60):
        frames=[]
        for i in range(fps*6):
            t=i/fps
            frames.append(dict(at=t,source_at=8000+t,candidates=[obstacle(1,90+15*math.sin(8*t)),obstacle(2,90-15*math.sin(8*t))],visible=True))
        cases.append(dict(id=f'fps_{fps}',split='held_out',duration_s=6,seed=18008,frames=frames,earcons=[],pause=[],mute=[],restart=[],stalled_output=[]))
    return dict(schema=1,data_kind='SYNTHETIC_UPSTREAM_SCHEDULER_REPLAY',sample_rate=44100,block_frames=441,
        contract='Source times are provenance only; scheduling uses monotonic at. VERIFIED labels are stipulated synthetic evidence, never model approval. Empty scene remains UNKNOWN.',cases=cases)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if a.output.exists(): p.error('Use a new output path; do not overwrite a published test set')
    a.output.write_text(json.dumps(build(),indent=2)+'\n',encoding='utf-8')
