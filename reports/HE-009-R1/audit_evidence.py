"""Verify R1 integrity fixes and immutable native/physical source evidence."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from physical_capture import validate_session
from validate_near_capture import validate

ROOT=Path('reports/HE-009-R1')
BASE='8fa1c4c74d00977db2cad2f6df4c66828fbf9714'
SOURCE='6df8facbd6cc887417c544504c3efa305aee1f7b'


def git(*args):return subprocess.check_output(['git',*args])
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--write-checksums',action='store_true');a=p.parse_args()
    assert git('branch','--show-current').decode().strip()=='feature/he-009-physical-benchmark'
    protected=['android','ios','config.py','model_integrity.py','research_depth_models.py','calibration_methods.py','calibration_evaluation.py',
        'depth_baseline.py','depth_engine.py','motion_ttc.py','auditory_budget.py','audio_synth.py','system_health.py','models/manifest.json','models/research-manifest.json',
        'tests/fixtures/he009','reports/HE-009','reports/HE-009.md','reports/HE-009-capture-guide-vi.md']
    assert not git('diff','--name-only',BASE,'--',*protected).strip()
    before=json.loads((ROOT/'before.json').read_text());after=json.loads((ROOT/'after.json').read_text())
    assert [r['passed'] for r in before['orientation']]==[True,False,False,False]
    assert all(r['passed'] for r in after['orientation'])
    assert before['missing_explicit_gt']['accepted'] and not after['missing_explicit_gt']['accepted']
    assert not before['zero_measurements']['index_saved'] and after['zero_measurements']['index_saved']
    assert after['zero_measurements']['inference_calls']==0 and not after['zero_measurements']['has_accuracy_metrics']
    for name,status in [('zero-benchmark.json','NO_VALID_MEASUREMENTS'),('unknown-orientation-benchmark.json','NOT_RUN')]:
        report=json.loads((ROOT/name).read_text());assert report['status']==status and report['inference_attempts']==0
        assert all(key not in report for key in ('summary','by_group','latency_ms','model_identity'))
    index=json.loads((ROOT/'zero-index.json').read_text());validate(index,'tests/fixtures/he009')
    assert not index['records'] and len(index['unavailable_records'])==4
    assert not (ROOT/'rejected-index.json').exists()
    for path in Path('tests/fixtures/he009_r1').rglob('*'):
        if path.is_file():
            assert path.read_bytes()==git('show',SOURCE+':'+path.as_posix()),path
            if path.name in ('rgb.png','annotations.json'):
                old=Path('tests/fixtures/he009')/path.relative_to('tests/fixtures/he009_r1')
                assert path.read_bytes()==old.read_bytes(),path
    validate_session('tests/fixtures/he009_r1')
    results=json.loads((ROOT/'synthetic-B0/results.json').read_text());report=results['desktop_B0']
    assert results['commit']==SOURCE and results['data_kind']=='SYNTHETIC_END_TO_END_ONLY'
    assert report['backend']=='DESKTOP_PYTHON_B0' and report['calibration_status']=='UNVERIFIED'
    assert report['status']=='COMPLETED' and report['summary']['valid']==4
    assert [r['rotation_degrees'] for r in report['rows']]==[0,90,180,270]
    provenance=json.loads((ROOT/'native-provenance.json').read_text());assert provenance['r1_source']==SOURCE
    for platform,item in provenance['platforms'].items():
        assert item['native_tree_at_ci']==item['native_tree_at_r1']
        assert not git('diff','--name-only',item['tested_commit'],SOURCE,'--',platform,'tests/fixtures/he009','tests/he009_capture_cases.json').strip()
        jobs=json.loads((ROOT/f'native-job-{item["run_id"]}.json').read_text())['jobs']
        assert jobs and all(j['conclusion']=='success' and j['status']=='completed' for j in jobs)
    manifest=ROOT/'evidence-checksums.json'
    if a.write_checksums:
        files=[Path(x) for x in git('ls-files','-z','--',str(ROOT),'reports/HE-009-R1.md','reproduce_he009_r1.py','tests/fixtures/he009_r1',
            'physical_capture.py','benchmark_physical_roi.py','annotate_physical_capture.py','validate_near_capture.py','models/near-capture.schema.json','reproduce_physical_kit.py',
            'tests/test_physical_capture.py','tests/test_physical_capture_r1.py').decode().split('\0') if x]
        manifest.write_text(json.dumps(dict(base=BASE,tested_source=SOURCE,sha256={p.as_posix():sha(p) for p in files if p!=manifest}),indent=2)+'\n')
    hashes=json.loads(manifest.read_text())['sha256']
    for path,digest in hashes.items():assert sha(path)==digest,path
    print('PASS: three before/after defects, four orientations, explicit GT, zero-inference reports, native/model/original data unchanged, '+str(len(hashes))+' checksums')


if __name__=='__main__':main()
