"""Run from repo root after the fixed-input benchmark; compare semantic results."""
import hashlib
import json
from pathlib import Path
import subprocess

root=Path('reports/HE-007-R2')
a=json.loads((root/'evaluation/results.json').read_text())
b=json.loads(Path('reports/HE-007-R1/evaluation/results.json').read_text())
assert a['manifest']==b['manifest']
assert len(a['rows'])==len(b['rows'])==792
skip={'engine_ms','detector_ms','model_total_ms'}
for x,y in zip(a['rows'],b['rows']):
    assert {k:v for k,v in x.items() if k not in skip}=={k:v for k,v in y.items() if k not in skip}
assert a['evidence']==b['evidence']
for name,digest in a['manifest'].items():
    assert hashlib.sha256((Path('reports/HE-007/blender-cases')/name).read_bytes()).hexdigest()==digest
protected=['config.py','android/app/src/main/java/com/horuseyes/app/Config.kt','ios/HorusEyes/Config.swift',
    'models','reports/HE-007/blender-cases','benchmark_hazard_engine.py']
assert not subprocess.check_output(['git','diff','23978a9','--',*protected])
print('PASS: same 66 images/GT/hashes; 792 semantic rows and all evidence payloads exactly match R1; protected model/Config/Blender/benchmark unchanged. Runtime measurements excluded from equality.')
