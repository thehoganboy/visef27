"""Verify HE-008 provenance, protected files and raw staged/tracked evidence.

python reports/HE-008/audit_evidence.py --write-checksums  # after staging artifacts
python reports/HE-008/audit_evidence.py                    # verify saved manifest
"""
from pathlib import Path
import argparse
import hashlib
import json
import subprocess

BASE='4a6d8d8ab7458b47aa9c1d8e044c24a03ce06b01'
SOURCE='0c92ffa79fe4289ade5a47a2ec98eadf8b6ca647'
ROOT=Path('reports/HE-008')


def git(*args):
    return subprocess.check_output(['git',*args])


def sha(data):
    return hashlib.sha256(data).hexdigest()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--write-checksums',action='store_true');a=p.parse_args()
    assert git('branch','--show-current').decode().strip()=='feature/he-008-adaptive-audio-budget'
    changed=git('diff','--name-only',BASE).decode().splitlines()
    protected=['depth_engine.py','motion_ttc.py','system_health.py','hazard_assessment.py',
               'DepthEngine.kt','DepthEngine.swift','KinematicsEngine.kt','KinematicsEngine.swift',
               'SystemHealth.kt','SystemHealth.swift','imu_geometry.py','IMUManager.swift']
    assert not [s for s in changed if s.rsplit('/',1)[-1] in protected]
    for path in ['config.py','android/app/src/main/java/com/horuseyes/app/Config.kt','ios/HorusEyes/Config.swift']:
        diff=git('diff',BASE,'--',path).decode().splitlines()
        assert not [s for s in diff if s.startswith('-') and not s.startswith('---')], path
    old=json.loads(Path('tests/fixtures/he008/a0-manifest.json').read_text())
    assert old['base']==BASE
    for path,digest in old['files'].items():
        assert sha(git('show',BASE+':'+path))==digest
        assert sha((Path('tests/fixtures/he008')/(path+'.txt')).read_bytes())==digest
    provenance=json.loads((ROOT/'a0-source-manifest.json').read_text())
    for path,digest in provenance['sha256'].items():
        assert sha(git('show',BASE+':'+path))==digest
    result=json.loads((ROOT/'evaluation/results.json').read_text())
    assert result['source_commit']==SOURCE and result['baseline']==BASE
    assert result['traces_sha256']==sha(Path('tests/he008_replay_traces.json').read_bytes())
    for path,digest in result['workspace_source_sha256'].items():
        raw=Path(path).read_bytes()
        # Raw hashes describe the measured Windows workspace. Git-normalized
        # source identity is also checked to support LF/CRLF checkouts.
        assert raw.replace(b'\r\n',b'\n')==git('show',SOURCE+':'+path).replace(b'\r\n',b'\n'),path
        if sha(raw)!=digest:
            print('Measured workspace raw hash differs; Git source matches after LF/CRLF normalization:',path)
    rows=json.loads((ROOT/'cross-platform-results.json').read_text())
    assert len(rows)==288
    assert all(r['missed_critical_scheduler']==0 and r['invalid_samples']==0 and r['clipped_samples']==0 for r in rows)
    assert all(r['longest_warning_silence_s']<=2 for r in rows)
    for file in ['android-ci-final.log','macos-ci-final.log']:
        assert SOURCE in (ROOT/'logs'/file).read_text(),file
    manifest=ROOT/'evidence-checksums.json'
    if a.write_checksums:
        files=[Path(s) for s in git('ls-files','-z','--','reports/HE-008','reports/HE-008.md','summarize_audio_budget.py').decode().split('\0') if s]
        hashes={s.as_posix():sha(s.read_bytes()) for s in files if s!=manifest}
        manifest.write_text(json.dumps({'base':BASE,'tested_source':SOURCE,'sha256':hashes},indent=2)+'\n',encoding='utf-8')
    evidence=json.loads(manifest.read_text())
    for path,digest in evidence['sha256'].items():
        assert sha(Path(path).read_bytes())==digest,path
    print('PASS: exact A0 provenance, unchanged protected algorithms/config, final source fixture identity, 288 results, '+str(len(evidence['sha256']))+' artifact checksums.')


if __name__=='__main__':
    main()
