"""Replay synthetic raw disparity and ground truth through the benchmark aggregator."""
import argparse
import json
from pathlib import Path
import platform
import sys
import tracemalloc

import numpy as np
import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
from depth_baseline import Metrics, distance_bins, project_disparity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frames', type=int, required=True)
    args = parser.parse_args()
    shape = (480, 640)
    pixels = np.arange(np.prod(shape), dtype=np.float32).reshape(shape)
    gt = pixels % 350 + 1
    raw = pixels % 1300
    thresholds = [config.DIST_CRITICAL_CM, config.DIST_DANGER_CM, config.DIST_WARNING_CM,
                  config.DIST_ALERT_CM, config.DIST_SAFE_CM]
    overall, bins = Metrics(), [Metrics() for _ in range(6)]
    process = psutil.Process()
    project_disparity(raw)
    baseline = process.memory_info().rss
    peak = baseline
    tracemalloc.start()
    for _ in range(args.frames):
        pred, near, far = project_disparity(raw)
        overall.add(gt, pred, near, far)
        for accumulator, mask in zip(bins, distance_bins(gt, thresholds)):
            accumulator.add(gt[mask], pred[mask], near[mask], far[mask])
            peak = max(peak, process.memory_info().rss)
    retained, traced_peak = tracemalloc.get_traced_memory()
    info = process.memory_info()
    assert overall.eligible == args.frames * np.prod(shape)
    assert sum(b.eligible for b in bins) == overall.eligible
    print(json.dumps(dict(kind='synthetic aggregation replay', frames=args.frames, shape=shape,
                          host=platform.platform(), baseline_rss_bytes=baseline,
                          sampled_peak_rss_bytes=peak, os_peak_working_set_bytes=getattr(info,'peak_wset',None),
                          final_rss_bytes=info.rss, traced_peak_bytes=traced_peak,
                          traced_retained_bytes=retained, eligible=overall.eligible), indent=2))


if __name__ == '__main__':
    main()
