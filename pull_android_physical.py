"""Read an explicitly selected Debug session via adb run-as without shell/binary redirection."""
import argparse
import json
from pathlib import Path
import re
import subprocess
from physical_capture import safe_path,validate_session


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--adb',default='adb');p.add_argument('--session',required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if not re.fullmatch(r'[0-9a-fA-F-]{36}',a.session):raise ValueError('Expected native session UUID')
    a.output.mkdir(parents=True,exist_ok=False)
    base=['exec-out','run-as','com.horuseyes.app','cat']
    remote='no_backup/physical-benchmark/'+a.session+'/'
    manifest=subprocess.check_output([a.adb,*base,remote+'manifest.json'])
    session=json.loads(manifest);(a.output/'manifest.json').write_bytes(manifest)
    for sample in session['samples']:
        for artifact in sample.get('artifacts',[]):
            path=safe_path(a.output,artifact['path']);path.parent.mkdir(parents=True,exist_ok=True)
            with path.open('xb') as f:subprocess.run([a.adb,*base,remote+artifact['path']],stdout=f,check=True)
    validate_session(a.output)
    print('VALIDATED; local copy only; no device capture or upload was initiated')


if __name__=='__main__':main()
