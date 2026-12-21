"""Retain every ablation and compare R1 against the archived HE-008 experiment."""
import json
from pathlib import Path

old=json.loads(Path('reports/HE-008/cross-platform-results.json').read_text())
new=json.loads(Path('reports/HE-008-R1/cross-platform-results.json').read_text())
key=lambda r:(r['platform'],r['case'],r['variant'])
before={key(r):r for r in old};after={key(r):r for r in new}
assert before.keys()==after.keys() and len(after)==288
comparisons=[]
for k,b in before.items():
    a=after[k]
    fields=['target_switches','hazard_alerts_per_minute','missed_critical_scheduler','critical_episodes','clipped_samples','invalid_samples']
    differences={f:[b[f],a[f]] for f in fields if b[f]!=a[f]}
    occupancy={f:a['occupancy_percent'][f]-b['occupancy_percent'][f] for f in ('warning','critical','fault','total')}
    # One stereo frame in the shortest observed six-second trace, percent units.
    tolerance=100/(6*44100*.98)
    assert not differences,(k,differences)
    assert all(abs(v)<=tolerance for v in occupancy.values()),(k,occupancy)
    if k[0]=='Python/Windows':
        assert a['pcm_sha256']==b['pcm_sha256'] and a['bus_sha256']==b['bus_sha256'],k
    comparisons.append(dict(platform=k[0],case=k[1],variant=k[2],occupancy_delta_percentage_points=occupancy,
                            event_metric_differences=differences,python_pcm_identical=(a['pcm_sha256']==b['pcm_sha256']) if k[0]=='Python/Windows' else None))
Path('reports/HE-008-R1/before-after-comparison.json').write_text(json.dumps(comparisons,indent=2)+'\n',encoding='utf-8')
print('PASS: same 288 ablations and event metrics; occupancy within one-frame tolerance; all 96 Python PCM/bus hashes exactly match prior HE-008. Host timing is retained separately and not expected identical.')
