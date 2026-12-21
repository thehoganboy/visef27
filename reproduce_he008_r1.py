"""Print shared timestamp reproduction traces with actual coordinator state.

Run before and after the fix; no models/devices or wall-clock timing involved.
"""
import json
import math
from pathlib import Path
from auditory_budget import AuditoryBudgetManager
from test_pipeline import _he001_obstacle, _he001_detection, _he001_kinematics


def frames(case, time_based, budget_class=AuditoryBudgetManager):
    budget=budget_class(time_based=time_based)
    for f in case['frames']:
        kind=f['kind'];at=None if f['at'] is None else float(f['at'])
        a=_he001_obstacle(1,35 if kind=='critical' else 45 if kind=='challenger' else 75,None,proximity=.8)[0]
        b=_he001_obstacle(2,65,None,proximity=.8)[0]
        pairs=[] if kind=='missing' else [(a,1.01 if kind=='challenger' else math.inf),(b,math.inf)]
        d=budget.coordinate(_he001_detection([o for o,_ in pairs]),_he001_kinematics(pairs,at))
        yield f,d,budget


if __name__=='__main__':
    import argparse, subprocess, sys, types
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--baseline',action='store_true');args=p.parse_args()
    cls=AuditoryBudgetManager
    if args.baseline:
        module=types.ModuleType('he008_r1_before');sys.modules[module.__name__]=module
        code=subprocess.check_output(['git','show','9e2fc02d4e5c4f38c8f643fa658e206678293890:auditory_budget.py']).decode()
        exec(compile(code,'9e2fc02:auditory_budget.py','exec'),module.__dict__);cls=module.AuditoryBudgetManager
    doc=json.loads(Path('tests/he008_scheduling_cases.json').read_text())
    failures=0
    for c in doc['timestamp_integrity']:
        for timed in (False,True):
            for f,d,b in frames(c,timed,cls):
                expected=f['expected_time' if timed else 'expected_legacy']
                proof=d.hazard_evidence.get('frame_timestamp_s')
                passed=(d.active_obstacle_id==expected and d.evidence_state==f['evidence'] and proof==f['proof_at'])
                failures+=not passed
                print(json.dumps(dict(case=c['id'],time_based=timed,input=f,selected=d.active_obstacle_id,
                    evidence=d.evidence_state,proof_at=proof,watermark=b._last_timestamp,
                    active_since=b._active_since,pending_since=b._pending_since,
                    last_seen=b._last_seen,pass_expected=passed),allow_nan=False))
    print('Mismatched frames:',failures)
