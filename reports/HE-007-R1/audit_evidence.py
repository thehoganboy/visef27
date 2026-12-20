"""Run from repository root; audit frozen inputs, real results and research fallback."""
import hashlib
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET
import jsonschema

ROOT=Path('reports/HE-007-R1')
BASE='46e404c90fb260d911ed9a046f5d6ed71796766e'
SOURCE='57d4a978ef804abf90ef8ee9f79ad0430ac8e671'
NATIVE='b3117872eb769802f7487cd5542386f9129a8e7c'


def git(*args):
    return subprocess.check_output(['git',*args],text=True,encoding='utf-8').strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    r=json.loads((ROOT/'evaluation/results.json').read_text())
    old=json.loads(Path('reports/HE-007/evaluation/results.json').read_text())
    assert r['source_commit']==SOURCE and r['research_mode']
    assert r['manifest']==old['manifest'], 'Test set changed'
    for path,digest in r['manifest'].items():
        assert sha(Path('reports/HE-007/blender-cases')/path)==digest
    assert len(r['rows'])==792 and len(r['model_inference'])==66
    for split,versions in r['summary'].items():
        by_version={v:{x['case_id']:x for x in r['rows'] if x['split']==split and x['version']==v} for v in versions}
        for version,cases in by_version.items():
            rows=list(cases.values());s=versions[version]
            assert len(rows)==66 and sum(x['gt_hazard'] for x in rows)==42
            assert s['missed_hazards']==sum(x['gt_hazard'] and x['prediction'] is not True for x in rows)
            assert s['false_alarms']==sum(not x['gt_hazard'] and x['prediction'] is True for x in rows)
            assert s['unavailable']==sum(x['prediction'] is None for x in rows)
            assert s['coverage']==(66-s['unavailable'])/66
            if 'INTEGRATED' in version:
                assert s['fallback_frames']==sum(x['fallback_used'] for x in rows)
                for key,x in cases.items():
                    b1=by_version['B1'][key]
                    assert x['b1_threat']==b1['status']
                    if b1['status']=='CRITICAL': assert x['status']=='CRITICAL'
                    if x['geometry_status']!='POSSIBLE_INTERSECTION':
                        assert x['prediction'] is b1['prediction'] and x['status']==b1['status']
                    if x['geometry_status']=='UNAVAILABLE': assert x['fallback_used']
                if split=='PREDICTED_EVIDENCE': assert s['fallback_frames']==66 and s['geometry_available']==0
        for current,previous in [('G2_GEOMETRY_ONLY','B2'),('G3_BOUNDED_GEOMETRY_ONLY','B3')]:
            previous_cases={x['case_id']:x for x in old['rows'] if x['split']==split and x['version']==previous}
            assert all(x['prediction'] is previous_cases[k]['prediction'] for k,x in by_version[current].items())
    assert json.loads((ROOT/'scene-summary.json').read_text())['evaluation_sha256']==sha(ROOT/'evaluation/results.json')
    schema=json.loads(Path('models/hazard-evidence.schema.json').read_text())
    native=json.loads((ROOT/'native-evidence.json').read_text())
    assert set(native)=={'Python','Kotlin','Swift'}
    for records in native.values():
        assert len(records)==3
        for x in records: jsonschema.validate(x,schema)
    junit=[ET.parse(p).getroot() for p in (ROOT/'android-junit').glob('TEST-*.xml')]
    assert sum(int(x.attrib['tests']) for x in junit)==21
    assert all(int(x.attrib['failures'])==int(x.attrib['errors'])==0 for x in junit)
    assert 'Ran 56 tests' in (ROOT/'logs/python-verified-final.log').read_text(encoding='utf-8')
    assert 'Executed 26 tests, with 0 failures' in (ROOT/'logs/swift-verified-final.log').read_text(encoding='utf-8')
    assert 'BUILD SUCCESSFUL' in (ROOT/'logs/android-ci-final.log').read_text(encoding='utf-8')
    assert '** BUILD SUCCEEDED **' in (ROOT/'logs/macos-ci-final.log').read_text(encoding='utf-8')
    model=json.loads(Path('models/research-manifest.json').read_text())['B0']
    assert sha(Path(model['path']))==model['sha256']
    protected=['config.py','android/app/src/main/java/com/horuseyes/app/Config.kt','ios/HorusEyes/Config.swift',
        'models/manifest.json','models/research-manifest.json','reports/HE-007/evaluation','reports/HE-007/blender-cases',
        'imu_geometry.py','android/app/src/main/java/com/horuseyes/app/research','ios/HorusEyes/Research',
        'ios/HorusEyes/Kinematics/IMUManager.swift']
    assert not git('diff',BASE,'--',*protected)
    assert not git('diff',NATIVE,'--','ios','android','tests')
    source_blobs={}
    for line in git('ls-tree','-r',SOURCE).splitlines():
        metadata,path=line.split('\t',1)
        if path.endswith(('.py','.kt','.swift','.json','.yml')) and not path.startswith('reports/'):
            source_blobs[path]=metadata.split()[2]
    logs=['motion-before.log','python-verified-final.log','swift-verified-final.log','android-verified-final.log',
          'pipeline-final.log','diagnostic-final.log','schema-final.log','benchmark-final.log','android-ci-final.log','macos-ci-final.log']
    files=[ROOT/'logs'/name for name in logs]
    files += [p for name in ('evaluation','android-junit') for p in (ROOT/name).rglob('*') if p.is_file()]
    files += [ROOT/name for name in ('native-evidence.json','scene-summary.json','audit_evidence.py')]
    manifest=dict(base=BASE,source_commit=SOURCE,native_ci_source=NATIVE,source_blobs=source_blobs,model=model,
        preserved_inputs=r['manifest'],protected_unchanged=protected,
        ci={'android':50662049206,'ios':50662049139},
        environment_reference='../HE-007/environment.json; ../HE-007/hardware.json (same host/packages)',
        artifacts={p.as_posix():sha(p) for p in sorted(files)},
        exclusions='Manifest excludes itself and audit stdout to avoid circular hashing. Old results remain unchanged.')
    (ROOT/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    print('PASS: same 66 images/GT and original results; 792 retained rows; 66 real model calls; '
          'integrated B1 fallback exact; no CRITICAL downgrade; old geometry-only predictions preserved; '
          'all miss/false-alarm/coverage denominators; 9 schema outputs; 56 Python/21 JVM/26 Swift; '
          'native source identity; unchanged Config/model manifests/research IMU; artifact hashes recorded.')


if __name__=='__main__':
    main()
