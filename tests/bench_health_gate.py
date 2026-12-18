"""Host-only cost of the production health gate at a chosen checkout."""
import argparse
from pathlib import Path
import sys
import time
import numpy as np
import psutil
parser = argparse.ArgumentParser()
parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
args = parser.parse_args()
sys.path.insert(0, str(args.root.resolve()))
from system_health import SystemHealth
from auditory_budget import BudgetDecision
class Clock:
    now = 0.
    def __call__(self): return self.now
clock = Clock()
health = SystemHealth(audio_enabled=False, clock=clock)
decision = BudgetDecision(is_active=True, threat_level="CRITICAL", active_obstacle_id=7,
                          dist_cm=35, evidence_state="CURRENT", volume_factor=1, cue_mode="SHARP_PING")
process = psutil.Process()
samples = []
for i in range(1, 10501):
    if i == 501:
        rss_before = process.memory_info().rss
        rss_peak = rss_before
        cpu_start = time.process_time_ns()
    clock.now = i/30.
    start = time.perf_counter_ns()
    assert health.camera_frame(i, clock.now)
    assert health.finish(health.begin(i, clock.now), decision)
    assert health.output().threat_level == "CRITICAL"
    if i > 500:
        samples.append((time.perf_counter_ns()-start)/1e3)
        if i % 100 == 0: rss_peak = max(rss_peak, process.memory_info().rss)
cpu_us = (time.process_time_ns()-cpu_start)/1e3/len(samples)
p50,p95,p99 = np.percentile(samples,[50,95,99])
print(f"[HE-002-R1 Python HOST] {args.root.name} 10000 gate cycles cpu_us/iter={cpu_us:.3f} "
      f"P50={p50:.3f} us P95={p95:.3f} us P99={p99:.3f} us RSS_start={rss_before//1024} KiB RSS_peak={rss_peak//1024} KiB")
