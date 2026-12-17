"""Compare the HE-001 and HE-002 Python decision-to-callback paths on fixed inputs."""

import argparse
from pathlib import Path
import sys
import time

import numpy as np
import psutil


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-root", type=Path)
    parser.add_argument("--trials", type=int, default=1500)
    args = parser.parse_args()
    root = args.baseline_root or Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root.resolve()))

    from audio_synth import SpatialAudioEngine
    from auditory_budget import AuditoryBudgetManager
    from depth_engine import ObstacleDetectionResult, SingleObstacle
    from main import process_detection
    from motion_ttc import KinematicsEngine

    class Clock:
        now = 1.0

        def __call__(self):
            return self.now

    clock = Clock()
    baseline = args.baseline_root is not None
    if baseline:
        audio = SpatialAudioEngine(open_stream=False)
    else:
        from system_health import SystemHealth
        health = SystemHealth(clock=clock)
        health.audio_progress()
        audio = SpatialAudioEngine(open_stream=False, health=health, clock=clock)
    kin = KinematicsEngine()
    budget = AuditoryBudgetManager()
    out = np.zeros((audio.BLOCK_FRAMES, 2), np.float32)
    process = psutil.Process()
    latencies = []
    rss_start = 0
    peak_rss = 0
    started = 0
    for i in range(200 + args.trials):
        if i == 200:
            rss_start = peak_rss = process.memory_info().rss
            started = time.process_time_ns()
        clock.now += 0.033
        obstacle = SingleObstacle(1, 320, 240, (270, 190, 100, 100), 0.6, 0.8, 35, "CRITICAL", 0.1, False)
        obs = ObstacleDetectionResult(320, 240, obstacle.bbox, 0.6, 0.8, 35, "CRITICAL", 0.1, False,
                                      {"LEFT": 250., "CENTER": 35., "RIGHT": 250.}, [obstacle])
        t0 = time.perf_counter_ns()
        if baseline:
            process_detection(obs, clock.now, kin, budget, audio, frame_id=i + 1)
            audio._audio_callback(out, len(out), None, None)
        else:
            assert health.camera_frame(i + 1, clock.now)
            ticket = health.begin(i + 1, clock.now)
            _, decision = process_detection(obs, clock.now, kin, budget, frame_id=i + 1)
            assert health.finish(ticket, decision)
            audio._stream_callback(out, len(out), None, None)
        if i >= 200:
            latencies.append((time.perf_counter_ns() - t0) / 1e3)
            if i % 25 == 0:
                peak_rss = max(peak_rss, process.memory_info().rss)
    cpu_us = (time.process_time_ns() - started) / (1e3 * args.trials)
    p50, p95, p99 = np.percentile(latencies, [50, 95, 99])
    print(f"[HE-002 Python host] {'HE-001' if baseline else 'HE-002'} iterations={args.trials} "
          f"cpu_us/iter={cpu_us:.3f} p50_us={p50:.3f} p95_us={p95:.3f} p99_us={p99:.3f} "
          f"rss_start_kib={rss_start // 1024} rss_peak_kib={peak_rss // 1024}")


if __name__ == "__main__":
    main()
