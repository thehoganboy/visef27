"""Audit R1 source provenance, frozen experiment, defaults and staged evidence.

Run --write-checksums after staging, then without arguments to verify the archive.
"""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import subprocess

ROOT=Path('reports/HE-008-R1')
BASE='9e2fc02d4e5c4f38c8f643fa658e206678293890'
SOURCE='9c949b443718892e7d7f41fb55cfccf7a05d06e1'
ANDROID='5d5b11f1b9cfcb883c1107b4d48fe571dee0bd57'
IOS='c6e1798f80dfe771a9d8610482b407a2201a915d'


def git(*args):
    return subprocess.check_output(['git',*args])


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def constants(raw):
    return {node.targets[0].id:ast.dump(node.value) for node in ast.parse(raw).body
            if isinstance(node,ast.Assign) and isinstance(node.targets[0],ast.Name)}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--write-checksums',action='store_true');a=p.parse_args()
    assert git('branch','--show-current').decode().strip()=='feature/he-008-adaptive-audio-budget'
    changed=git('diff','--name-only',BASE).decode().splitlines()
    protected=['depth_engine.py','motion_ttc.py','system_health.py','hazard_assessment.py',
               'DepthEngine.kt','DepthEngine.swift','KinematicsEngine.kt','KinematicsEngine.swift',
               'SystemHealth.kt','SystemHealth.swift','PipelineSupervisor.swift','imu_geometry.py']
    assert not [path for path in changed if path.rsplit('/',1)[-1] in protected]
    assert not git('diff','--name-only',BASE,'--','reports/HE-008','reports/HE-008.md','tests/he008_replay_traces.json','tests/fixtures/he008').strip()
    old=constants(git('show',BASE+':config.py'));new=constants(Path('config.py').read_bytes())
    assert all(new[name]==value for name,value in old.items()),'old Python config changed'
    assert new['AUDIO_TIME_HYSTERESIS_RESEARCH']=='Constant(value=False)'
    for path in ['android/app/src/main/java/com/horuseyes/app/Config.kt','ios/HorusEyes/Config.swift']:
        diff=git('diff',BASE,'--',path).decode().splitlines()
        assert not [s for s in diff if s.startswith('-') and not s.startswith('---')],path
    fixtures=['tests/he008_scheduling_cases.json','tests/he008_replay_traces.json','tests/golden_test_cases.json']
    for commit,platform in [(ANDROID,'android'),(IOS,'ios')]:
        assert not git('diff','--name-only',commit,SOURCE,'--',platform,*fixtures).strip()
    result=json.loads((ROOT/'evaluation/results.json').read_text())
    assert result['source_commit']==SOURCE
    assert result['traces_sha256']==sha(Path('tests/he008_replay_traces.json').read_bytes())
    assert result['code_diff_sha256']==sha(b'')
    for path,digest in result['workspace_source_sha256'].items():
        raw=Path(path).read_bytes()
        assert raw.replace(b'\r\n',b'\n')==git('show',SOURCE+':'+path).replace(b'\r\n',b'\n'),path
    rows=json.loads((ROOT/'cross-platform-results.json').read_text())
    assert len(rows)==288 and len({(r['platform'],r['case'],r['variant']) for r in rows})==288
    assert all(r['missed_critical_scheduler']==0 and r['clipped_samples']==0 and r['invalid_samples']==0 and r['longest_warning_silence_s']<=2 for r in rows)
    comparison=json.loads((ROOT/'before-after-comparison.json').read_text())
    assert len(comparison)==288 and all(not r['event_metric_differences'] for r in comparison)
    assert sum(r['python_pcm_identical'] is True for r in comparison)==96
    for file,commit in [('android-ci-final.log',ANDROID),('macos-ci-final.log',IOS)]:
        text=(ROOT/'logs'/file).read_text()
        assert commit in text,file
    cases=json.loads(Path(fixtures[0]).read_text())['timestamp_integrity']
    assert sum(len(c['frames']) for c in cases)*2==62
    for file,count in [('python-before-current-fixtures.log',43),('python-after-current-fixtures.log',0)]:
        lines=(ROOT/'logs'/file).read_text().splitlines()
        entries=[json.loads(s) for s in lines if s.startswith('{')]
        assert len(entries)==62 and sum(not r['pass_expected'] for r in entries)==count
    manifest=ROOT/'evidence-checksums.json'
    if a.write_checksums:
        paths=[Path(s) for s in git('ls-files','-z','--',str(ROOT),'reports/HE-008-R1.md','reproduce_he008_r1.py','summarize_audio_budget.py').decode().split('\0') if s]
        hashes={path.as_posix():sha(path.read_bytes()) for path in paths if path!=manifest}
        manifest.write_text(json.dumps(dict(base=BASE,tested_source=SOURCE,android_ci_commit=ANDROID,ios_ci_commit=IOS,sha256=hashes),indent=2)+'\n',encoding='utf-8')
    data=json.loads(manifest.read_text())
    for path,digest in data['sha256'].items():
        assert sha(Path(path).read_bytes())==digest,path
    print('PASS: 62 shared reproduction steps, 288 ablations, 96 identical Python PCM hashes, unchanged prior evidence/inputs/algorithm config, CI source identity, '+str(len(data['sha256']))+' artifact checksums.')


if __name__=='__main__':
    main()
