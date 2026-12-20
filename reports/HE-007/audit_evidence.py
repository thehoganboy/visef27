"""Validate the frozen HE-007 archive and write its non-self-referential manifest.

Run from the repository root after the final tests/benchmark. No metrics are generated.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

import cv2
import jsonschema
import numpy as np


ROOT = Path('reports/HE-007')
SOURCE = '692f604fec1e196b19a34ac62128e484445c74b4'
BASE = 'b944851'


def git(*args):
    return subprocess.check_output(['git', *args], text=True, encoding='utf-8').strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    data = json.loads((ROOT/'evaluation/results.json').read_text())
    assert data['source_commit'] == SOURCE
    index = json.loads((ROOT/'blender-cases/index.json').read_text())
    assert len(index) == 66 and len({r['scenario'] for r in index}) == 11
    for relative, digest in data['manifest'].items():
        assert sha(ROOT/'blender-cases'/relative) == digest, relative
    for case in index:
        directory = ROOT/'blender-cases'/case['case_id']
        assert cv2.imread(str(directory/'rgb.png')).shape == (120, 160, 3)
        for name in ('depth.npy', 'mask.npy'):
            assert np.load(directory/name).shape == (120, 160)
    assert len(data['rows']) == 528 and len(data['model_inference']) == 66
    for split, versions in data['summary'].items():
        for version, summary in versions.items():
            rows = [r for r in data['rows'] if r['split'] == split and r['version'] == version]
            assert len(rows) == 66 and sum(r['gt_hazard'] for r in rows) == 42
            assert summary['missed_hazards'] == sum(r['gt_hazard'] and r['prediction'] is not True for r in rows)
            assert summary['false_alarms'] == sum(not r['gt_hazard'] and r['prediction'] is True for r in rows)
            assert summary['unavailable'] == sum(r['prediction'] is None for r in rows)
            assert summary['coverage'] == (66-summary['unavailable'])/66
            if split == 'PREDICTED_EVIDENCE' and version in ('B2', 'B3'):
                assert summary['unavailable'] == 66
    scene_summary = json.loads((ROOT/'scene-summary.json').read_text())
    assert scene_summary['evaluation_sha256'] == sha(ROOT/'evaluation/results.json')
    schema = json.loads(Path('models/hazard-evidence.schema.json').read_text())
    native = json.loads((ROOT/'native-evidence.json').read_text())
    assert set(native) == {'Python', 'Swift', 'Kotlin'}
    for records in native.values():
        assert len(records) == 3
        for record in records:
            jsonschema.validate(record, schema)
            assert record['calibration_trust'] == 'UNVERIFIED'
    junit = [ET.parse(p).getroot() for p in (ROOT/'android-junit').glob('TEST-*.xml')]
    assert sum(int(r.attrib['tests']) for r in junit) == 21
    assert all(int(r.attrib['failures']) == 0 and int(r.attrib['errors']) == 0 for r in junit)
    assert 'Ran 55 tests' in (ROOT/'logs/python-verified-final.log').read_text(encoding='utf-8')
    assert 'Executed 26 tests, with 0 failures' in (ROOT/'logs/swift-verified-final.log').read_text(encoding='utf-8')
    assert 'BUILD SUCCESSFUL' in (ROOT/'logs/android-verified-final.log').read_text(encoding='utf-8')
    assert '** BUILD SUCCEEDED **' in (ROOT/'logs/macos-ci-verified-final.log').read_text(encoding='utf-8')
    assert 'BUILD SUCCESSFUL' in (ROOT/'logs/android-ci-verified-final.log').read_text(encoding='utf-8')
    protected = ['config.py', 'android/app/src/main/java/com/horuseyes/app/Config.kt',
                 'ios/HorusEyes/Config.swift', 'models/manifest.json', 'models/research-manifest.json']
    protected += [p for p in git('ls-tree', '-r', '--name-only', BASE).splitlines()
                  if p.endswith(('.onnx', '.onnx.data', '.mlmodel', '.mlmodelc', '.tflite'))
                  or 'calibration' in p.lower() and p.endswith('.json')]
    assert not git('diff', BASE, '--', *protected), 'Protected configuration/model changed'
    pchip = 'ios/HorusEyes/Math/PchipInterpolator.swift'
    original = git('show', BASE+':'+pchip)
    current = Path(pchip).read_text().replace('#if canImport(Accelerate)\n', '').replace('#endif\n', '').strip()
    assert current == original, 'PCHIP evaluator changed'
    # CI applies to the exact source/fixtures, even when later commits only archive evidence.
    assert not git('diff', SOURCE, '--', 'ios', 'android', 'tests'), 'Native CI source mismatch'
    source_paths = git('ls-tree', '-r', '--name-only', SOURCE).splitlines()
    source_paths = [p for p in source_paths if p.startswith(('ios/', 'android/', 'tests/', '.github/workflows/'))
                    or p.endswith('.py') or p == 'models/hazard-evidence.schema.json']
    sources = {p: git('rev-parse', SOURCE+':'+p) for p in source_paths}
    selected_logs = ['python-verified-final.log', 'swift-verified-final.log', 'android-verified-final.log',
                     'pipeline-verified-final.log', 'diagnostic-verified-final.log', 'schema-verified-final.log',
                     'benchmark-verified-final.log', 'android-ci-verified-final.log', 'macos-ci-verified-final.log',
                     'android-ci-sdk-failure.log', 'android-ci-wrapper-failure.log',
                     'blender-final.log', 'blender-contact-validation.log']
    files = [ROOT/'logs'/name for name in selected_logs]
    files += [p for directory in ('blender-cases', 'evaluation', 'android-junit')
              for p in (ROOT/directory).rglob('*') if p.is_file()]
    files += [ROOT/name for name in ('environment.json', 'hardware.json', 'native-evidence.json',
              'scene-summary.json', 'scenarios.png', 'changes.txt', 'audit_evidence.py')]
    model = json.loads(Path('models/research-manifest.json').read_text())['B0']
    assert sha(Path(model['path'])) == model['sha256']
    manifest = dict(source_commit=SOURCE, checkpoint='c5d00bf', baseline=git('rev-parse', BASE),
        source_identity='Git blob IDs avoid checkout line-ending ambiguity; artifacts use raw SHA-256.',
        source_blobs=sources, model=model, protected_unchanged=protected,
        ci={'android': {'run': 50627638180, 'job': 156219051349, 'conclusion': 'success', 'commit': SOURCE},
            'ios': {'run': 50627638211, 'job': 156219051843, 'conclusion': 'success', 'commit': SOURCE}},
        artifacts={p.as_posix(): sha(p) for p in sorted(files)},
        exclusions='Manifest excludes itself, audit stdout and report to avoid circular hashing. '
                   'Model file is referenced by its existing verified checksum, not duplicated.')
    (ROOT/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n', encoding='utf-8')
    print('PASS: 66 rendered frames /11 scenes; 528 ablation rows; 66 real model calls; '
          'input hashes/shapes; miss/unavailable denominators; predicted geometry unavailable; '
          '9 schema records; 21 JVM /55 Python /26 Swift; CI source identity; '
          'unchanged Config/model/calibration/PCHIP; SHA-256 manifest written.')


if __name__ == '__main__':
    main()
