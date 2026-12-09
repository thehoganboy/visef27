"""Paired timely-warning and false-episode scoring for section III.2.1."""

import argparse
from pathlib import Path
from statistics import mean, median
import subprocess

from experiment.common.protocol import NativeReplay, chart, cue_intervals, load_dataset, save_provenance, write_csv


VARIANTS = ("B0", "B1", "B2", "B3", "B3-Q", "B3-S", "B0*")
EPISODE_GAP_S = 2


def episodes(intervals, max_gap=0.000001):
    merged = []
    for begin, end in intervals:
        if merged and begin <= merged[-1][1] + max_gap:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((begin, end))
    return merged


def annotated(segments):
    seen = set()
    negative_seconds = 0
    for segment in segments.values():
        start, end = segment["start_s"], segment["end_s"]
        bounds = list(segment.get("negative", []))
        for event in segment.get("hazards", []):
            key = event["id"]
            if key in seen or not start <= event["onset_s"] <= event["deadline_s"] <= event["reference_s"] <= end:
                raise ValueError(f"Duplicate or invalid hazard {key}")
            seen.add(key)
        bounds.sort()
        last = start
        for low, high in bounds:
            overlap = any(low < ev["reference_s"] and high > ev["onset_s"] for ev in segment.get("hazards", []))
            if overlap or not last <= low < high <= end:
                raise ValueError(f"Invalid negative interval in {segment['id']}")
            negative_seconds += high - low
            last = high
    return len(seen), negative_seconds


def score(replay, configuration, segments, threshold):
    rows, false, audio = [], [], []
    rendered_seconds = total_seconds = 0
    for segment in segments.values():
        key = segment["id"]
        frames = replay.run(configuration, segment, threshold)
        cues = episodes(cue_intervals(frames, warnings_only=True))
        used = set()
        for event in sorted(segment.get("hazards", []), key=lambda e: (e["deadline_s"], e["onset_s"], e["id"])):
            match = next((i for i, (begin, _) in enumerate(cues)
                          if i not in used and event["onset_s"] <= begin <= event["deadline_s"]), None)
            warning = None if match is None else cues[match][0]
            if match is not None:
                used.add(match)
            rows.append({"configuration": configuration, "segment": key, "event": event["id"],
                         "onset_s": event["onset_s"], "deadline_s": event["deadline_s"], "warning_s": warning,
                         "outcome": "FN" if warning is None else "TP",
                         "lead_s": None if warning is None else event["reference_s"] - warning})
        for low, high in segment.get("negative", []):
            overlaps = ((max(low, begin), min(high, end)) for begin, end in cues if begin < high and end > low)
            for begin, end in episodes(overlaps, EPISODE_GAP_S):
                false.append({"configuration": configuration, "segment": key, "start_s": begin, "end_s": end})
        duration = segment["end_s"] - segment["start_s"]
        total_seconds += duration
        rendered_seconds += sum(end - begin for begin, end in episodes(cue_intervals(frames, warnings_only=False)))
        for frame in frames:
            audio.append({"configuration": configuration, "segment": key, "timestamp": frame["timestamp"],
                          "occupancy_percent": frame["occupancy_percent"], "rendered_s": sum(
                              end - begin for begin, end in frame["rendered"]),
                          "cue_mode": frame.get("rendered_mode"), "hazard_id": frame.get("hazard_id"),
                          **{key: frame[key] for key in ("suppressed", "preemptions", "overrides")}})
    leads = [row["lead_s"] for row in rows if row["lead_s"] is not None]
    _, negative = annotated(segments)
    counts = {k: sum(group[-1][k] for group in
                     ([row for row in audio if row["segment"] == name] for name in segments))
              for k in ("suppressed", "preemptions", "overrides")}
    summary = {"configuration": configuration, "threshold_cm": threshold, "TP": len(leads),
               "FN": len(rows) - len(leads), "recall": len(leads) / len(rows) if rows else None,
               "false_episodes": len(false), "negative_minutes": negative / 60,
               "false_per_minute": len(false) * 60 / negative if negative else None,
               "mean_lead_s": mean(leads) if leads else None, "median_lead_s": median(leads) if leads else None,
               "occupancy_percent": 100 * rendered_seconds / total_seconds, **counts}
    return summary, rows, false, audio


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--development", type=Path, help="Separate annotated manifest directory for B0*")
    parser.add_argument("--out", type=Path, default=Path("artifacts/experiment_01"))
    args = parser.parse_args()
    try:
        manifest, evaluation = load_dataset(args.dataset, "experiment_01")
        count, seconds = annotated(evaluation)
        fixture = manifest["provenance"]["kind"] == "synthetic-fixture"
        if not fixture and (count != 240 or abs(seconds - 3600) > 0.001):
            raise ValueError(f"Expected 240 events and 3600 negative seconds. Found {count} and {seconds:g}")
        dev_path = args.development or args.dataset / "development"
        dev_manifest, development = load_dataset(dev_path, "experiment_01")
        if fixture != (dev_manifest["provenance"]["kind"] == "synthetic-fixture"):
            raise ValueError("Development and evaluation provenance must use the same evidence class")
        eval_hashes = {s["sha256"] for s in evaluation.values()}
        dev_hashes = {s["sha256"] for s in development.values()}
        if eval_hashes & dev_hashes or set(evaluation) & set(development) or not annotated(development)[0]:
            raise ValueError("Development must have labeled hazards and independent recording IDs and bytes")
        with NativeReplay() as replay:
            target = score(replay, "B3", development, 150)[0]["recall"]
            trials = [score(replay, "B0*", development, cm)[0] for cm in range(50, 301, 10)]
            fit = min(trials, key=lambda row: (abs(row["recall"] - target), row["false_episodes"], row["threshold_cm"]))
            results = [score(replay, config, evaluation, fit["threshold_cm"] if config == "B0*" else 150)
                       for config in VARIANTS]
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Experiment 1: {exc}\n")

    args.out.mkdir(parents=True, exist_ok=True)
    summaries = [result[0] for result in results]
    write_csv(args.out, "summary.csv", summaries)
    for idx, name, fields in (
        (1, "event_results.csv", ["configuration", "segment", "event", "onset_s", "deadline_s", "warning_s", "outcome", "lead_s"]),
        (2, "false_alerts.csv", ["configuration", "segment", "start_s", "end_s"]),
        (3, "audio_budget.csv", None),
    ):
        write_csv(args.out, name, [row for result in results for row in result[idx]], fields)
    for name, metric, label in (
        ("recall.png", "recall", "Timely-warning recall"),
        ("false_alerts.png", "false_per_minute", "False episodes per minute"),
        ("lead_time.png", "median_lead_s", "Median warning lead time (s)"),
    ):
        chart(args.out, name, VARIANTS, {label: [row[metric] for row in summaries]}, label)
    save_provenance(args.out, [manifest, dev_manifest], VARIANTS, study="III.2.1",
                    development_target_recall=target, development_selected=fit, development_trials=trials,
                    false_episode_gap_s=EPISODE_GAP_S,
                    event_matching="Earliest unused rendered hazard cue onset in inclusive onset–deadline, ordered by deadline")


if __name__ == "__main__":
    main()
