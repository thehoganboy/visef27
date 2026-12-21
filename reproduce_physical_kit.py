"""Reproduce HE-009 import -> same-frame validation -> annotation -> B0/profile.

Only the known SYNTHETIC fixture is eligible for automatic annotations. Physical
captures must use the human annotation tool; this command refuses to invent GT.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
from physical_capture import annotate,import_session,validate_session
from validate_near_capture import validate
from profile_physical_session import profile
from benchmark_physical_roi import evaluate


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--native-zip',type=Path);p.add_argument('--run-B0',action='store_true');a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=False);root=a.output/'session'
    fixture=Path(__file__).parent/'tests/fixtures/he009'
    if a.native_zip:s=import_session(a.native_zip,root)
    else:shutil.copytree(fixture,root);s=validate_session(root)
    if s['data_kind']!='SYNTHETIC_CAPTURE' or s['device']['kind']!='SYNTHETIC':raise ValueError('No automatic ground truth for real/emulator captures')
    original=json.loads((fixture/'manifest.json').read_text());labels=json.loads((fixture/'annotations.json').read_text())
    known={next(x['sha256'] for x in sample['artifacts'] if x['role']=='rgb'):label for sample,label in zip(original['samples'],labels)}
    annotations=[]
    for sample in s['samples']:
        if sample['status']!='COMPLETE':continue
        image_hash=next(x['sha256'] for x in sample['artifacts'] if x['role']=='rgb')
        if image_hash not in known:raise ValueError('Unknown image; cannot supply synthetic oracle GT')
        annotations.append({**known[image_hash],'sample_id':sample['sample_id']})
    index=annotate(root,annotations)
    (a.output/'index.json').write_text(json.dumps(index,indent=2,allow_nan=False)+'\n')
    report=dict(data_kind='SYNTHETIC_END_TO_END_ONLY',commit=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        validation=validate(index,root),profile=profile(root),physical_benchmark='NOT_RUN: no physically measured dataset')
    if a.run_B0:
        from research_depth_models import ResearchAdapter
        report['desktop_B0']=evaluate(index,root,ResearchAdapter('B0'))
    else:report['desktop_B0']=dict(status='NOT_RUN',reason='--run-B0 not requested')
    (a.output/'results.json').write_text(json.dumps(report,indent=2,allow_nan=False)+'\n')
    print('PASS: synthetic end-to-end workflow; physical benchmark NOT_RUN')


if __name__=='__main__':main()
