"""HE-009 evidence/protected-source audit. --write-checksums after staging."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from physical_capture import validate_session
from validate_near_capture import validate

ROOT=Path('reports/HE-009')
BASE='ae9553162a5a73bdcb8b45689b7fe2cb1cd2fcb8'
SOURCE='56ea1e10a4e4c3cc473badd01e51cbb2396a4f6f'


def git(*args):return subprocess.check_output(['git',*args])
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--write-checksums',action='store_true');a=p.parse_args()
    assert git('branch','--show-current').decode().strip()=='feature/he-009-physical-benchmark'
    protected=['config.py','auditory_budget.py','audio_synth.py','auditory_schedule.py','motion_ttc.py','hazard_assessment.py','system_health.py',
        'calibration_methods.py','model_integrity.py','research_depth_models.py','replay_imu_geometry.py','models/manifest.json','models/research-manifest.json',
        'android/app/src/main/assets/midas_small.onnx','android/app/src/main/java/com/horuseyes/app/Config.kt',
        'android/app/src/main/java/com/horuseyes/app/budget','android/app/src/main/java/com/horuseyes/app/audio','android/app/src/main/java/com/horuseyes/app/health',
        'android/app/src/main/java/com/horuseyes/app/kinematics','ios/HorusEyes/Config.swift','ios/HorusEyes/Budget','ios/HorusEyes/Audio',
        'ios/HorusEyes/Health/SystemHealth.swift','ios/HorusEyes/Kinematics/KinematicsEngine.swift','ios/HorusEyes/Math']
    assert not git('diff','--name-only',BASE,'--',*protected).strip(),'Protected algorithms/model/gates changed'
    validate_session('tests/fixtures/he009')
    for path in Path('tests/fixtures/he009').rglob('*'):
        if path.is_file():assert path.read_bytes()==git('show',SOURCE+':'+path.as_posix()),path
    for name in ['synthetic-e2e','native-kotlin-e2e','native-swift-e2e','accepted-final-reproduction']:
        root=ROOT/name;s=validate_session(root/'session')
        assert s['data_kind']=='SYNTHETIC_CAPTURE'
        index=json.loads((root/'index.json').read_text());validate(index,root/'session')
        result=json.loads((root/'results.json').read_text())
        assert result['data_kind']=='SYNTHETIC_END_TO_END_ONLY'
        assert result['desktop_B0']['backend']=='DESKTOP_PYTHON_B0' and result['desktop_B0']['calibration_status']=='UNVERIFIED'
        assert result['desktop_B0']['summary']['valid']==len(index['records'])
        assert 'NOT_RUN' in result['physical_benchmark']
        if name=='accepted-final-reproduction':assert result['commit']==SOURCE
    for name in ['physical-accuracy-NOT_RUN.json','device-profiling-NOT_RUN.json']:
        assert json.loads((ROOT/name).read_text())['status']=='NOT_RUN'
    ci=json.loads((ROOT/'ci.json').read_text())
    for platform in ('android','ios'):
        item=ci[platform];assert item['conclusion']=='success'
        assert not git('diff','--name-only',item['tested_commit'],SOURCE,'--',platform,'tests/fixtures/he009','tests/he009_capture_cases.json').strip()
        text=(ROOT/'logs'/item['log']).read_text();assert item['tested_commit'] in text
    # Actual downloaded Swift synthetic export uses this unchanged storage core.
    assert not git('diff','--name-only','535b682e6f081bced5ef3adbb619ac17ba5821a4',SOURCE,'--','ios/HorusEyes/Research/PhysicalSessionStore.swift').strip()
    manifest=ROOT/'evidence-checksums.json'
    if a.write_checksums:
        paths=[Path(x) for x in git('ls-files','-z','--',str(ROOT),'reports/HE-009.md','reports/HE-009-capture-guide-vi.md',
            'physical_capture.py','annotate_physical_capture.py','benchmark_physical_roi.py','profile_physical_session.py','pull_android_physical.py','export_capture_imu.py','reproduce_physical_kit.py',
            'models/physical-session.schema.json','models/near-capture.schema.json','tests/fixtures/he009','tests/he009_capture_cases.json').decode().split('\0') if x]
        manifest.write_text(json.dumps(dict(base=BASE,tested_source=SOURCE,sha256={x.as_posix():sha(x) for x in paths if x!=manifest}),indent=2)+'\n')
    hashes=json.loads(manifest.read_text())['sha256']
    for path,digest in hashes.items():assert sha(path)==digest,path
    print('PASS: protected production source/model unchanged, three actual synthetic writer/B0 workflows, NOT_RUN physical reports, CI source identity, '+str(len(hashes))+' artifact hashes')


if __name__=='__main__':main()
