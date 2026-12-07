"""Paired quality and warning-termination scoring for section III.2.4."""

import argparse
from collections import Counter
from pathlib import Path
from statistics import mean
import subprocess

from experiment.common.protocol import NativeReplay, chart, cue_intervals, load_dataset, save_provenance, write_csv
from experiment.experiment_01.run import episodes


QUALITY = ("normal", "mild_motion", "strong_motion", "low_light")
TERMINATION = {"remaining": 40, "avoided": 40, "degraded": 20}
DIRECTIONS = {"left", "right", "forward", "stop"}


def partition(manifest, segments):
    quality, termination = [], []
    for segment in segments.values():
        start, end = segment["start_s"], segment["end_s"]
        if segment["part"] == "4A" and segment["condition"] in QUALITY:
            for label in segment["reference"]:
                if (not start <= label["start_s"] < label["end_s"] <= end
                        or not isinstance(label["hazard"], bool)
                        or not set(label["directions"]) <= DIRECTIONS
                        or not label["directions"]):
                    raise ValueError(f"Invalid direction label for {segment['id']}")
            ordered = sorted(segment["reference"], key=lambda row: row["start_s"])
            if not ordered or any(a["end_s"] > b["start_s"] for a, b in zip(ordered, ordered[1:])):
                raise ValueError(f"Missing or overlapping direction labels for {segment['id']}")
            quality.append({**segment, "reference": ordered})
        elif segment["part"] == "4B" and segment["condition"] in TERMINATION:
            if not start < segment["assessment_s"] <= segment["deadline_s"] <= end:
                raise ValueError(f"Invalid assessment interval for {segment['id']}")
            termination.append(segment)
        else:
            raise ValueError(f"Unknown part/condition for {segment['id']}")
    if not quality or not termination:
        raise ValueError("Both 4A and 4B require independently labeled segments")
    if manifest["provenance"]["kind"] == "recorded":
        if Counter(row["condition"] for row in quality) != dict.fromkeys(QUALITY, 40):
            raise ValueError("4A requires 40 segments per condition")
        if Counter(row["condition"] for row in termination) != TERMINATION:
            raise ValueError("4B requires 40 remaining, 40 avoided, and 20 degraded segments")
    return quality, termination


def quality_score(segment, config, frames):
    trace = []
    cue_starts = [start for start, _ in episodes(cue_intervals(frames, warnings_only=True))]
    incorrect = withheld = false_safe = missed = transitions = 0
    first_latency = []
    prior_caution = False
    label_index = 0
    for frame in frames:
        time = frame["timestamp"]
        caution = frame["state"] == "caution"
        transitions += caution and not prior_caution
        prior_caution = caution
        labels = segment["reference"]
        while label_index < len(labels) and time >= labels[label_index]["end_s"]:
            label_index += 1
        label = labels[label_index] if label_index < len(labels) and time >= labels[label_index]["start_s"] else None
        direction = frame["direction"]
        unknown = direction == "withheld"
        wrong = bool(label and not unknown and direction not in label["directions"])
        unsafe = bool(label and label["hazard"] and frame["state"] == "clear" and direction == "forward")
        incorrect += wrong
        false_safe += unsafe
        withheld += bool(label and unknown)
        trace.append({"configuration": config, "segment": segment["id"], "condition": segment["condition"],
                      "timestamp": time, "direction": direction, "incorrect": wrong, "false_safe": unsafe,
                      "reference_hazard": label["hazard"] if label else None,
                      "reference_directions": "|".join(label["directions"]) if label else "",
                      "caution": caution, "q": frame.get("q"), "luminance": frame.get("luminance"),
                      "laplacian_variance": frame.get("laplacian_variance"), "depth_valid": frame["depth_valid"],
                      "valid_fraction": frame["valid_fraction"], "stale": frame["stale"]})
    for label in segment["reference"]:
        if label["hazard"]:
            warning = next((time for time in cue_starts if label["start_s"] <= time < label["end_s"]), None)
            if warning is None:
                missed += 1
            else:
                first_latency.append(warning - label["start_s"])
    quality = [row["q"] for row in trace if row["q"] is not None]
    return {"configuration": config, "segment": segment["id"], "condition": segment["condition"],
            "frames": len(trace), "incorrect_directions": incorrect, "withheld": withheld, "missed_hazards": missed,
            "false_safe": false_safe, "caution_transitions": transitions,
            "invalid_or_stale": sum(not row["depth_valid"] or row["stale"] for row in trace),
            "mean_q": mean(quality) if quality else None,
            "warning_latency_s": mean(first_latency) if first_latency else None}, trace


def termination_score(segment, config, frames):
    assessment = segment["assessment_s"]
    condition = segment["condition"]
    initial_warning = any(row["state"] == "warning" for row in frames if row["timestamp"] < assessment)
    assessed = [row for row in frames if row["timestamp"] >= assessment]
    if not assessed:
        raise ValueError(f"No frames in assessment interval for {segment['id']}")
    termination_reason = "immediate_termination" if config == "B2" else "verified_clearance"
    outcome = next((row for row in assessed if row["state"] == "clear" and row["reason"] == termination_reason), None)
    latency = outcome["timestamp"] - assessment if outcome else None
    timely = bool(outcome and outcome["timestamp"] <= segment["deadline_s"])
    trace = []
    for frame in frames:
        trace.append({"configuration": config, "segment": segment["id"], "condition": condition,
                      **{key: frame[key] for key in ("timestamp", "a", "h", "n", "s", "e", "state", "reason")},
                      "rendered_s": sum(end - start for start, end in frame["rendered"]),
                      "termination_latency_s": latency if frame is outcome else None})
    return {"configuration": config, "segment": segment["id"], "condition": condition,
            "warning_before_assessment": initial_warning, "termination_s": outcome["timestamp"] if outcome else None,
            "termination_latency_s": latency, "incorrect_termination": condition == "remaining" and bool(outcome),
            "correct_timely": condition == "avoided" and timely,
            "caution": any(row["state"] == "caution" for row in assessed),
            "false_safe": condition != "avoided" and any(row["state"] == "clear" for row in assessed),
            "continued_warning": condition == "avoided" and any(
                row["state"] == "warning" and row["timestamp"] > segment["deadline_s"] for row in assessed)}, trace


def summarize(rows, configs, conditions, count_keys, average_keys):
    result = []
    for config in configs:
        for condition in conditions:
            selected = [row for row in rows if row["configuration"] == config and row["condition"] == condition]
            if not selected:
                continue
            summary = {"configuration": config, "condition": condition, "segments": len(selected)}
            for key in count_keys:
                summary[key] = sum(row[key] for row in selected)
            for key in average_keys:
                values = [row[key] for row in selected if row[key] is not None]
                summary[key] = mean(values) if values else None
            if "invalid_or_stale" in summary:
                summary["invalid_or_stale_rate"] = summary["invalid_or_stale"] / summary["frames"]
            if "false_safe" in summary:
                summary["false_safe_rate"] = summary["false_safe"] / summary.get("frames", len(selected))
            result.append(summary)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path("artifacts/experiment_04"))
    args = parser.parse_args()
    try:
        manifest, segments = load_dataset(args.dataset, "experiment_04")
        quality, termination = partition(manifest, segments)
        with NativeReplay() as replay:
            a = [quality_score(segment, configuration, replay.run(configuration, segment))
                 for configuration in ("B0", "B3") for segment in quality]
            b = [termination_score(segment, configuration, replay.run(configuration, segment))
                 for configuration in ("B2", "B3") for segment in termination]
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Experiment 4: {exc}\n")
    args.out.mkdir(parents=True, exist_ok=True)
    a_rows = [summary for summary, _ in a]
    b_rows = [summary for summary, _ in b]
    a_summary = summarize(a_rows, ("B0", "B3"), QUALITY, (
        "frames", "incorrect_directions", "missed_hazards", "false_safe", "caution_transitions", "withheld",
        "invalid_or_stale"), ("mean_q", "warning_latency_s"))
    b_summary = summarize(b_rows, ("B2", "B3"), TERMINATION, (
        "incorrect_termination", "correct_timely", "caution", "false_safe", "continued_warning",
        "warning_before_assessment"), ("termination_latency_s",))
    for name, rows in (
        ("quality_segment_results.csv", a_rows), ("quality_summary.csv", a_summary),
        ("quality_metrics.csv", [row for _, trace in a for row in trace]),
        ("termination_event_results.csv", b_rows), ("termination_summary.csv", b_summary),
        ("termination_trace.csv", [row for _, trace in b for row in trace]),
    ):
        write_csv(args.out, name, rows)

    def values(rows, condition, metric, config):
        return next((r[metric] for r in rows if r["condition"] == condition and r["configuration"] == config), None)

    comparisons = [("remaining", "incorrect_termination"), ("avoided", "correct_timely"), ("degraded", "caution")]
    table = [{"condition": cond, "metric": metric,
              **{c: values(b_summary, cond, metric, c) for c in ("B2", "B3")}} for cond, metric in comparisons]
    write_csv(args.out, "table_6.csv", table)
    chart(args.out, "incorrect_directions.png", QUALITY, {
        c: [values(a_summary, cond, "incorrect_directions", c) for cond in QUALITY] for c in ("B0", "B3")
    }, "Incorrect advisory frames")
    chart(args.out, "false_safe_missed.png", ("False-safe frames", "Missed hazards"), {
        c: [sum(row[metric] for row in a_summary if row["configuration"] == c)
            for metric in ("false_safe", "missed_hazards")] for c in ("B0", "B3")
    }, "Count")
    chart(args.out, "termination.png", ("Incorrect stop", "Timely stop", "Caution"), {
        c: [row[c] for row in table] for c in ("B2", "B3")
    }, "Segments")
    save_provenance(args.out, [manifest], ["B0", "B2", "B3"], study="III.2.4",
                    quality_unit="advisory frames and independently labeled hazard intervals",
                    termination_unit="segments, using the first qualifying termination after assessment")


if __name__ == "__main__":
    main()
