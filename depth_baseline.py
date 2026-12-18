"""Reproducible RGB-D benchmark; measured predictions only, no fitted test data."""
import argparse
import csv
import json
import platform
import time
import bisect
from pathlib import Path
import cv2
import numpy as np
import config
from model_integrity import ResearchDepthModel, sha256, MANIFEST


def load_pairs(root, dataset, index=None):
    root = Path(root).resolve()
    rows = []
    if dataset == 'nyu':
        if index is None:
            raise ValueError('NYU requires CSV: rgb,depth,unit,scene (scene may be empty)')
        with Path(index).open(newline='') as f:
            for row in csv.DictReader(f):
                rows.append(dict(rgb=root / row['rgb'], depth=root / row['depth'],
                                 unit=row['unit'], group=row.get('scene', '')))
    else:
        # Official TUM timestamps; nearest unused depth within the documented 20 ms association window.
        for association in sorted(root.rglob('rgb.txt')):
            def timestamps(path):
                return [line.split()[:2] for line in path.read_text().splitlines()
                        if line.strip() and not line.lstrip().startswith('#')]
            depths = timestamps(association.parent / 'depth.txt')
            depths.sort(key=lambda item: float(item[0]))
            times = [float(item[0]) for item in depths]
            used = set()
            for at, rgb in sorted(timestamps(association), key=lambda item: float(item[0])):
                candidates = range(bisect.bisect_left(times,float(at)-.020),
                                   bisect.bisect_right(times,float(at)+.020))
                choices = [(abs(float(at)-times[i]), i, depths[i][1]) for i in candidates if i not in used]
                if not choices:
                    continue
                _, i, dep = min(choices)
                used.add(i)
                rows.append(dict(rgb=association.parent / rgb, depth=association.parent / dep,
                                 unit='tum5000', group=str(association.parent.relative_to(root)) or root.name))
    if not rows:
        raise ValueError('No RGB-D pairs')
    for row in rows:
        if row['unit'] not in ('mm', 'cm', 'm', 'tum5000'):
            raise ValueError('Explicit supported depth unit required')
        for key in ('rgb', 'depth'):
            row[key] = row[key].resolve()
            if not row[key].is_relative_to(root) or not row[key].is_file():
                raise ValueError('Missing/out-of-root dataset member: ' + str(row[key]))
            row[key+'_sha256'] = sha256(row[key])
    return rows


def split_pairs(rows):
    groups = sorted({row['group'] for row in rows})
    if '' in groups or len(groups) < 2:
        return [], rows, 'UNVERIFIED: missing scene metadata or fewer than two groups; no calibration performed'
    cutoff = max(1, int(len(groups)*.2))
    calibration = [r for r in rows if r['group'] in groups[:cutoff]]
    test = [r for r in rows if r['group'] not in groups[:cutoff]]
    for key in ('rgb_sha256', 'depth_sha256'):
        if {r[key] for r in calibration} & {r[key] for r in test}:
            raise ValueError('Content leakage across scene split: ' + key)
    return calibration, test, 'GROUP_DISJOINT_AND_CONTENT_CHECKED'


def metrics(gt, pred):
    gt, pred = np.asarray(gt), np.asarray(pred)
    eligible = np.isfinite(gt) & (gt > 0)
    valid = eligible & np.isfinite(pred) & (pred > 0)
    n, denominator = int(valid.sum()), int(eligible.sum())
    if not n:
        return dict(n=0, eligible=denominator, valid_rate=0 if denominator else None,
                    mae_cm=None, rmse_cm=None, abs_rel=None, delta1=None)
    g, p = gt[valid], pred[valid]
    return dict(n=n, eligible=denominator, valid_rate=n/denominator,
                mae_cm=float(np.mean(abs(p-g))), rmse_cm=float(np.sqrt(np.mean((p-g)**2))),
                abs_rel=float(np.mean(abs(p-g)/g)), delta1=float(np.mean(np.maximum(p/g, g/p) < 1.25)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', choices=['nyu', 'tum'], required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--index', type=Path)
    parser.add_argument('--model', default='android/app/src/main/assets/midas_small.onnx')
    parser.add_argument('--data-kind', choices=['real', 'synthetic', 'simulated'], required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = dict(status='NOT_RUN', data_kind=args.data_kind, model=args.model,
                  manifest_sha256=sha256(MANIFEST), host=platform.platform(),
                  config_sha256=sha256(Path(config.__file__)), python=platform.python_version(),
                  numpy=np.__version__, opencv=cv2.__version__, threads=2,
                  tum_association='timestamp-ordered nearest unused depth, max difference 0.020 seconds',
                  thresholds_cm=[config.DIST_CRITICAL_CM, config.DIST_DANGER_CM,
                                 config.DIST_WARNING_CM, config.DIST_ALERT_CM, config.DIST_SAFE_CM])
    inference_started = False
    try:
        rows = load_pairs(args.root, args.dataset, args.index)
        calibration, test, split = split_pairs(rows)
        model = ResearchDepthModel(args.model)
        from depth_engine import _PCHIP_MODEL, _KNOT_RAWS
        # Warm-up is inference on an actual test RGB, excluded from latency.
        warmup = cv2.imread(str(test[0]['rgb']))
        if warmup is None:
            raise ValueError('Unreadable warm-up RGB')
        inference_started = True
        model.infer(warmup)
        gt_all, predictions, latencies = [], [], []
        for row in test:
            rgb = cv2.imread(str(row['rgb']))
            gt = np.load(row['depth'], allow_pickle=False) if row['depth'].suffix == '.npy' else cv2.imread(str(row['depth']), cv2.IMREAD_UNCHANGED)
            if rgb is None or gt is None or gt.ndim != 2 or gt.dtype == np.uint8:
                raise ValueError('Unreadable RGB or ambiguous/non-metric depth encoding')
            gt = gt.astype(np.float64)*dict(mm=.1, cm=1, m=100, tum5000=.02)[row['unit']]
            if gt.shape != rgb.shape[:2]:
                raise ValueError('RGB/depth not registered; explicit registration required')
            start = time.perf_counter_ns()
            raw = model.infer(rgb)
            pred = _PCHIP_MODEL(np.clip(raw, min(_KNOT_RAWS), max(_KNOT_RAWS)))
            pred[~np.isfinite(raw) | (raw <= 0)] = np.nan
            latencies.append((time.perf_counter_ns()-start)/1e6)
            gt_all.append(gt.ravel()); predictions.append(pred.ravel())
        gt, pred = np.concatenate(gt_all), np.concatenate(predictions)
        bounds = [0] + report['thresholds_cm'] + [float('inf')]
        report.update(status='COMPLETED', calibration_compatibility=model.spec['calibration_compatibility'],
                      split_validation=split, metrics=metrics(gt, pred),
                      calibration_fitting='NONE; existing PCHIP unchanged; historical training/test overlap UNVERIFIED',
                      zones=[dict(lower_cm=a, upper_cm=b if np.isfinite(b) else None,
                                  metrics=metrics(gt[(gt > a) & (gt <= b)], pred[(gt > a) & (gt <= b)]))
                             for a, b in zip(bounds[:-1], bounds[1:])],
                      latency_ms=dict(p50=float(np.percentile(latencies, 50)), p95=float(np.percentile(latencies, 95)),
                                      includes='preprocessing + ORT + resize + existing PCHIP; excludes file I/O'),
                      calibration=[{k:str(v) for k,v in r.items()} for r in calibration],
                      test=[{k:str(v) for k,v in r.items()} for r in test])
    except (ValueError, OSError, KeyError) as error:
        report['status'] = 'FAILED' if inference_started else 'NOT_RUN'
        report['reason'] = str(error)
    except Exception as error:
        report.update(status='FAILED',reason=type(error).__name__+': '+str(error))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False)+'\n')
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if report['status'] == 'COMPLETED' else 2


if __name__ == '__main__':
    raise SystemExit(main())
