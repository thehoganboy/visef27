"""Extract HE-008 native production PCM evidence; never substitute missing runs.

Run after benchmark_audio_budget.py and after saving decoded final CI job logs.
Outputs retain every case, including negative ablations. Latencies are host/mock only.
"""
import argparse
import csv
import gzip
import json
from pathlib import Path
import re
import statistics


def markers(path, marker):
    lines = path.read_text(encoding='utf-8', errors='strict').splitlines()
    for i, line in enumerate(lines):
        token = '[' + marker + '] '
        if token in line:
            payload = line.split(token, 1)[1].strip()
            try:
                value = json.loads(payload)
            except json.JSONDecodeError:
                # XCTest stdout/stderr interleaved once in the saved Release job.
                # Rejoin actual split bytes, never impute or discard a record.
                assert 'Test Case ' in payload, (path, i, payload)
                prefix = payload.split('Test Case ', 1)[0]
                candidates = []
                for j in range(i+1, min(i+20, len(lines))):
                    tail = re.sub(r'^\d{4}-\d\d-\d\dT\S+ ', '', lines[j])
                    try:
                        joined=json.loads(prefix+tail)
                        if isinstance(joined,dict) and {'case','variant','platform'} <= joined.keys():
                            candidates.append((j,joined))
                    except json.JSONDecodeError:
                        pass
                assert len(candidates) == 1, (path, i, 'ambiguous/missing continuation')
                j, value = candidates[0]
                print(f'REASSEMBLED exact XCTest log fragments: {path}:{i+1}+{j+1}')
            yield value


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=Path('reports/HE-008'))
    a = p.parse_args(); root = a.root
    python = json.loads((root/'evaluation/results.json').read_text())
    fixtures = json.loads(Path('tests/he008_replay_traces.json').read_text())
    expected = {(c['id'], v) for c in fixtures['cases'] for v in ('A0','A1','A2','A3')}
    assert len(expected) == 96
    results = {'Python/Windows': python['summaries']}
    paths = {'Kotlin/JVM Ubuntu CI': root/'logs/android-ci-final.log',
             'Swift/macOS CI Release': root/'logs/macos-ci-final.log'}
    for platform, path in paths.items():
        rows = list(markers(path, 'HE008_NATIVE'))
        assert len(rows) == 96, (platform, len(rows), 'missing/duplicate replay; NOT_RUN')
        results[platform] = rows
        with gzip.open(root/(platform.split('/')[0].lower()+'-scheduling.jsonl.gz'), 'wt', encoding='utf-8') as f:
            for record in markers(path, 'HE008_SCHEDULE'):
                f.write(json.dumps(record, allow_nan=False)+'\n')
    flat = []
    for platform, rows in results.items():
        assert len(rows) == 96 and {(r['case'], r['variant']) for r in rows} == expected
        for r in rows:
            assert r['missed_critical_scheduler'] == 0, (platform, r)
            assert r['invalid_samples'] == 0 and r['clipped_samples'] == 0, (platform, r)
            assert r['longest_warning_silence_s'] <= 2.0, (platform, r)
            assert (r['critical_preemption_pcm_timeline_ms']['max'] or 0) <= 10
            out = dict(r, platform=platform)
            flat.append(out)
    (root/'cross-platform-results.json').write_text(json.dumps(flat, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    fields = ['platform','case','split','variant','pcm_observed_coverage',
              'warning_percent','critical_percent','fault_percent','total_percent',
              'hazard_alerts_per_minute','target_switches','time_to_first_alert_ms',
              'longest_warning_silence_s','missed_critical_scheduler','clipped_samples','invalid_samples',
              'critical_p50_ms','critical_p95_ms','critical_p99_ms','critical_max_ms',
              'coordinator_p50_ms','coordinator_p95_ms','renderer_p50_ms','renderer_p95_ms']
    with (root/'cross-platform-summary.csv').open('w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fields, extrasaction='ignore'); w.writeheader()
        for r in flat:
            out = dict(r)
            out.update({k+'_percent':v for k,v in r['occupancy_percent'].items()})
            out.update({'critical_'+k+'_ms':v for k,v in r['critical_preemption_pcm_timeline_ms'].items() if k != 'count'})
            for key, name in [('coordinator_overhead_ms','coordinator'),('renderer_with_measurement_overhead_ms','renderer')]:
                out.update({name+'_'+q+'_ms':r[key][q] for q in ('p50','p95')})
            w.writerow(out)
    lines = ['# Generated HE-008 evidence tables', '',
             'All values below use synthetic input and actual production PCM on a host. '+
             'Occupancy means normalized either-channel amplitude >1e-4. '+
             'Case means are descriptive, not independent statistical trials.', '',
             '| Platform | Split | Variant | Mean warning % | Mean total % | Mean alerts/min | Target switches | Missed critical | Max warning silence s |',
             '|---|---|---|---:|---:|---:|---:|---:|---:|']
    for platform, rows in results.items():
        for split in ('development','held_out'):
            for v in ('A0','A1','A2','A3'):
                group = [r for r in rows if r['split']==split and r['variant']==v]
                assert group
                lines.append('| '+platform+' | '+split+' | '+v+' | '+
                    ' | '.join([f"{statistics.mean(r['occupancy_percent']['warning'] for r in group):.4f}",
                                f"{statistics.mean(r['occupancy_percent']['total'] for r in group):.4f}",
                                f"{statistics.mean(r['hazard_alerts_per_minute'] for r in group):.2f}",
                                str(sum(r['target_switches'] for r in group)),
                                str(sum(r['missed_critical_scheduler'] for r in group)),
                                f"{max(r['longest_warning_silence_s'] for r in group):.6f}"])+ ' |')
    lines += ['', '| Platform | Sustained warning A0 % | A3 % | Relative reduction % | Held-out cases lower/equal/higher warning occupancy A3 vs A0 |',
              '|---|---:|---:|---:|---|']
    for platform, rows in results.items():
        by = {(r['case'],r['variant']):r for r in rows}
        old=by['sustained_verified_warning','A0']['occupancy_percent']['warning']
        new=by['sustained_verified_warning','A3']['occupancy_percent']['warning']
        delta=[by[c['id'],'A3']['occupancy_percent']['warning']-by[c['id'],'A0']['occupancy_percent']['warning']
               for c in fixtures['cases'] if c['split']=='held_out']
        lines.append(f'| {platform} | {old:.6f} | {new:.6f} | {100*(old-new)/old:.3f} | '+
                     f'{sum(d < -1e-9 for d in delta)}/{sum(abs(d)<=1e-9 for d in delta)}/{sum(d > 1e-9 for d in delta)} |')
    lines += ['', 'Per-case values, all latency quantiles and stage overhead: [CSV](cross-platform-summary.csv).',
              'Full precision, sensitivity, conditions and onset arrays where captured: [JSON](cross-platform-results.json).',
              'Overhead quantiles are per-trace host wall durations; they are not CPU utilization or device guarantees.', '']
    (root/'tables.md').write_text('\n'.join(lines), encoding='utf-8')
    print(f'PASS: {len(flat)} case/variant/platform rows, zero missed critical/clipping/invalid, bounded observed warning gaps.')
    for platform, rows in results.items():
        lat = [r['critical_preemption_pcm_timeline_ms']['max'] for r in rows if r['critical_preemption_pcm_timeline_ms']['max'] is not None]
        print(platform, 'critical episodes',sum(r['critical_episodes'] for r in rows), 'max virtual PCM latency ms',max(lat),
              'max warning gap s',max(r['longest_warning_silence_s'] for r in rows))


if __name__ == '__main__':
    main()
