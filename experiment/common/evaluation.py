"""Điều phối replay video, ghép nhãn độc lập và tính chỉ số nghiên cứu."""

import argparse
from collections import defaultdict
import math
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import pandas as pd

from experiment.common.depth_estimation import prepare
from experiment.common.excel_export import write_workbook
from experiment.common.protocol import ROOT, NativeReplay, configure_cli_output, sha256
from experiment.common.video_loader import discover
from experiment.experiment_01.run import VARIANTS, annotated, score
from experiment.experiment_04.run import quality_score, summarize, termination_score

QUALITY = ("normal_light", "mild_motion", "strong_motion", "low_light")
TERMINATION = {"remaining_hazard": "remaining", "cleared_hazard": "avoided",
               "degraded_observation": "degraded"}
VARIANTS_04 = ("quality_B0", "quality_B3", "termination_B2", "termination_B3")
COLUMNS = {
    "Events": "video event_id onset_s end_s deadline_s obstacle_direction reference_cm reference_state",
    "Negative": "video start_s end_s",
    "Quality": "video condition start_s end_s reference_state directions",
    "Termination": ("video condition start_s end_s reference_state hazard_remains assessment_s "
                    "clearance_s deadline_s degraded_start_s degraded_end_s"),
}
QUALITY_COUNTS = ("frames", "incorrect_directions", "withheld", "missed_hazards", "false_safe",
                  "caution_transitions", "invalid_or_stale")
TERMINATION_COUNTS = ("incorrect_termination", "correct_timely", "caution", "false_safe", "continued_warning",
                      "warning_before_assessment")


def load_labels(path, names):
    if not path.is_file():
        print(f"Thiếu nhãn {path}. Chỉ xuất dự đoán cho video chưa gán nhãn.")
        return {name: [] for name in names}
    workbook = pd.read_excel(path, sheet_name=list(names), engine="openpyxl", dtype=object)
    result = {}
    for name, data in workbook.items():
        missing = set(COLUMNS[name].split()) - set(data.columns)
        if missing:
            raise ValueError(f"{path.name}/{name}: thiếu cột {', '.join(sorted(missing))}")
        result[name] = data.dropna(how="all").astype(object).where(pd.notna(data), None).to_dict("records")
    return result


def time_value(row, key):
    try:
        value = float(row[key])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{row.get('video')}: {key} phải là số giây") from exc
    if not math.isfinite(value):
        raise ValueError(f"{row['video']}: {key} phải hữu hạn")
    return value


def bounds(row, segment, low="start_s", high="end_s"):
    begin, end = time_value(row, low), time_value(row, high)
    if not segment["start_s"] <= begin < end <= segment["end_s"]:
        raise ValueError(f"{row['video']}: khoảng {low}–{high} nằm ngoài thời gian quan sát")
    return begin, end


def reference_state(row):
    state = str(row["reference_state"]).strip().lower()
    if state not in ("hazard", "clear", "unknown"):
        raise ValueError(f"{row['video']}: reference_state dùng hazard, clear hoặc unknown")
    return state


def attach_labels(segments, labels):
    for sheet, rows in labels.items():
        for row in rows:
            name = str(row["video"]).strip().replace("\\", "/")
            if name not in segments:
                raise ValueError(f"{sheet}: không tìm thấy video {name}. Dùng đường dẫn tương đối từ thư mục videos.")
            segment = segments[name]
            if sheet == "Events":
                start, end = bounds(row, segment, "onset_s")
                event_id = str(row["event_id"]).strip() if row["event_id"] is not None else ""
                if not event_id or reference_state(row) != "hazard":
                    raise ValueError(f"{name}: cần event_id và reference_state=hazard")
                segment.setdefault("hazards", []).append(dict(id=event_id, onset_s=start,
                    reference_s=end, deadline_s=time_value(row, "deadline_s"),
                    obstacle_direction=row["obstacle_direction"], reference_cm=row["reference_cm"]))
            elif sheet == "Negative":
                segment.setdefault("negative", []).append(bounds(row, segment))
            elif sheet == "Quality":
                start, end = bounds(row, segment)
                state = reference_state(row)
                condition = str(row["condition"]).lower()
                directions = [d.strip() for d in str(row["directions"] or "").lower().split("|") if d.strip()]
                if condition not in QUALITY or set(directions) - {"left", "right", "forward", "stop"}:
                    raise ValueError(f"{name}: điều kiện hoặc hướng tham chiếu không hợp lệ")
                segment.setdefault("quality", []).append(dict(start_s=start, end_s=end, condition=condition,
                    hazard={"hazard": True, "clear": False, "unknown": None}[state], directions=directions))
            else:
                start, end = bounds(row, segment)
                assessment = time_value(row, "assessment_s")
                deadline = time_value(row, "deadline_s")
                condition = TERMINATION.get(str(row["condition"]).lower())
                state = reference_state(row)
                if condition is None or not start < assessment <= deadline <= end:
                    raise ValueError(f"{name}: điều kiện hoặc mốc ngắt âm không hợp lệ")
                remains = str(row["hazard_remains"]).strip().lower()
                expected = {"remaining": ("hazard", {"yes", "true", "1"}),
                            "avoided": ("clear", {"no", "false", "0"}),
                            "degraded": ("unknown", {"unknown"})}
                expected_state, expected_remains = expected[condition]
                if state != expected_state or remains not in expected_remains:
                    raise ValueError(f"{name}: reference_state/hazard_remains không khớp condition")
                if condition == "avoided" and time_value(row, "clearance_s") != assessment:
                    raise ValueError(f"{name}: assessment_s phải trùng clearance_s")
                if condition == "degraded":
                    degraded_start, _ = bounds(row, segment, "degraded_start_s", "degraded_end_s")
                    if assessment != degraded_start:
                        raise ValueError(f"{name}: assessment_s phải trùng degraded_start_s")
                segment.setdefault("termination", []).append(dict(
                    condition=condition, start_s=start, end_s=end, assessment_s=assessment,
                    deadline_s=deadline, reference_state=state, clearance_s=row["clearance_s"],
                    degraded_start_s=row["degraded_start_s"], degraded_end_s=row["degraded_end_s"]))
    for segment in segments.values():
        for key in ("quality", "termination"):
            intervals = sorted(segment.get(key, []), key=lambda row: row["start_s"])
            if any(a["end_s"] > b["start_s"] for a,b in zip(intervals, intervals[1:])):
                raise ValueError(f"{segment['id']}: khoảng {key} chồng nhau")
    annotated(segments)


def prepare_set(root, directory, engine, interval):
    result = {}
    for index, path in enumerate(discover(root)):
        name = path.relative_to(root).as_posix()
        result[name] = dict(id=name, **prepare(path, directory / f"clip-{index}.jsonl", engine, interval))
    return result


class RecordedPredictions:
    def __init__(self, frames):
        self.frames = frames

    def run(self, _configuration, segment, _threshold):
        return self.frames[segment["id"]]


def fit_threshold(replay, development, evaluation, standard_threshold):
    if not annotated(development)[0]:
        raise ValueError("B0_star cần sự kiện đã chú thích trong tập development")
    if {s["video_sha256"] for s in development.values()} & {s["video_sha256"] for s in evaluation.values()}:
        raise ValueError("Tập development và evaluation chứa video trùng nhau")
    target = score(replay, "B3", development, standard_threshold)[0]["recall"]
    trials = [score(replay, "B0*", development, threshold)[0] for threshold in range(50, 301, 10)]
    best = min(trials, key=lambda row: (abs(row["recall"] - target), row["false_episodes"], row["threshold_cm"]))
    return best["threshold_cm"], target, best["recall"]


def study_one(config, segments, threshold, frames, sheets):
    cached = RecordedPredictions(frames)
    priorities = {(name, frame["timestamp"]): frame.get("priority")
                  for name, predictions in frames.items() for frame in predictions}
    summary, events, false, audio = score(cached, config, segments, threshold)
    for row in events:
        label = next(event for event in segments[row["segment"]]["hazards"] if event["id"] == row["event"])
        row.update(obstacle_direction=label["obstacle_direction"], reference_cm=label["reference_cm"],
                   reference_state="hazard", end_s=label["reference_s"])
    sheets["Events"].extend(events)
    sheets["False Alerts"].extend(false)
    for row in audio:
        # Điểm ưu tiên tại thời điểm quyết định, trước khi bộ phát xét ngân sách.
        row["priority"] = priorities.get((row["segment"], row["timestamp"]))
    sheets["Audio Budget"].extend(audio)
    for name, segment in segments.items():
        video = score(cached, config, {name: segment}, threshold)[0]
        if not segment.get("hazards"):
            video.update(TP=None, FN=None)
        if not segment.get("negative"):
            video.update(false_episodes=None, negative_minutes=None)
        sheets["Video Results"].append(dict(video=name, source_fps=segment["source_fps"], **video))
    if not events:
        summary.update(TP=None, FN=None)
    if not summary["negative_minutes"]:
        summary.update(false_episodes=None, negative_minutes=None)
    sheets["Summary"].append(dict(summary, status="scored" if events or summary["negative_minutes"] else "predictions_only"))


def study_four(config, variant, segments, frames, sheets):
    section = "Quality" if config.startswith("quality") else "Termination"
    rows = []
    for name, segment in segments.items():
        labels = segment.get(section.lower(), [])
        for index, label in enumerate(labels, 1):
            clip = [frame for frame in frames[name] if label["start_s"] <= frame["timestamp"] <= label["end_s"]]
            if not clip:
                raise ValueError(f"{name}: đoạn {section} không có frame được lấy mẫu")
            selected = dict(segment, condition=label["condition"], id=f"{name}#{index}")
            if section == "Quality":
                result, trace = quality_score(dict(selected, reference=[label]), variant, clip)
                if not label["directions"]:
                    result["incorrect_directions"] = None
                    for row in trace:
                        row["incorrect"] = None
                if label["hazard"] is None:
                    result.update(missed_hazards=None, false_safe=None)
                    for row in trace:
                        row["false_safe"] = None
            else:
                result, trace = termination_score(dict(selected, **label), variant, clip)
                for row in trace:
                    row.update({k: label[k] for k in ("reference_state", "clearance_s", "degraded_start_s", "degraded_end_s")})
            rows.append(dict(result, configuration=config, video=name))
            sheets[section].extend(dict(row, configuration=config, video=name) for row in trace)
        if not labels:
            sheets["Video Results"].append(dict(video=name, configuration=config, status="predictions_only"))
    sheets["Video Results"].extend(rows)
    if not rows:
        sheets["Summary"].append(dict(configuration=config, status="predictions_only"))
        return
    counts = QUALITY_COUNTS if section == "Quality" else TERMINATION_COUNTS
    average = ("mean_q", "warning_latency_s") if section == "Quality" else ("termination_latency_s",)
    for condition in sorted({row["condition"] for row in rows}):
        subset = [row for row in rows if row["condition"] == condition]
        known = tuple(k for k in counts if all(row[k] is not None for row in subset))
        summary = summarize(subset, [config], [condition], known, average)[0]
        sheets["Summary"].append(dict(summary, comparison=f"{config} / {condition}", status="scored"))


def frame_export(config, segment, frames):
    previous_caution = False
    prior_end = None
    for sample, frame in zip(segment["samples"], frames, strict=True):
        timestamp = frame["timestamp"]
        hazard = next((event for event in segment.get("hazards", [])
                       if event["onset_s"] <= timestamp <= event["reference_s"]), None)
        negative = any(start <= timestamp < end for start, end in segment.get("negative", []))
        quality = next((label for label in segment.get("quality", [])
                        if label["start_s"] <= timestamp < label["end_s"]), None)
        termination = next((label for label in segment.get("termination", [])
                            if label["assessment_s"] <= timestamp <= label["end_s"]), None)
        state = ("hazard" if hazard else "clear" if negative else
                 {True: "hazard", False: "clear", None: "unknown"}[quality["hazard"]] if quality else
                 termination["reference_state"] if termination else None)
        caution = frame["state"] == "caution"
        cue_starts = []
        for begin, end in frame["rendered"]:
            if (prior_end is None or begin - prior_end > 1e-6) and frame.get("rendered_mode") in (0, 1):
                cue_starts.append(begin)
            prior_end = end
        yield dict(sample, **{k: v for k,v in frame.items() if k not in ("timestamp", "rendered")},
                   video=segment["id"], configuration=config, reference_hazard_state=state,
                   predicted_hazard=frame["state"] == "warning",
                   caution_transition=caution and not previous_caution,
                   warning_onset_s=cue_starts[0] if cue_starts else None)
        previous_caution = caution


def run(study, configurations, defaults):
    configure_cli_output()
    parser = argparse.ArgumentParser(description="Replay MiDaS và xuất kết quả nghiên cứu Excel")
    parser.add_argument("--videos", default=defaults[0])
    parser.add_argument("--annotations", default=defaults[1])
    parser.add_argument("--output", default=defaults[2])
    parser.add_argument("--frame-interval", type=int, default=defaults[3])
    parser.add_argument("--development", default="data/experiment_01/development")
    parser.add_argument("--synthetic-fixture", action="store_true", help="Đánh dấu video kiểm thử tổng hợp")
    args = parser.parse_args()
    root, annotation, output, development = (ROOT / path for path in
                                              (args.videos, args.annotations, args.output, args.development))
    names = ("Events", "Negative") if study == 1 else ("Quality", "Termination")
    tabs = ["Summary", "Video Results", "Frame Data", "Parameters"]
    tabs += ["Events", "False Alerts", "Audio Budget"] if study == 1 else ["Quality", "Termination"]
    sheets = {name: [] for name in tabs}
    try:
        if args.frame_interval < 1:
            raise ValueError("frame-interval phải từ 1 trở lên")
        discover(root)
        labels = load_labels(annotation, names)
        from python.depth_engine import DepthEstimator
        from python.config import DEMO_MODEL_PATH
        with TemporaryDirectory(prefix="vampior-video-") as temp:
            engine = DepthEstimator()
            directory = Path(temp)
            segments = prepare_set(root, directory, engine, args.frame_interval)
            attach_labels(segments, labels)
            revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
            model = ROOT / DEMO_MODEL_PATH
            params = dict(git_commit=revision, input_kind="synthetic-fixture" if args.synthetic_fixture else "recorded-rgb",
                          video_dir=str(root), annotation_file=str(annotation),
                          annotation_sha256=sha256(annotation) if annotation.is_file() else None,
                          model_path=DEMO_MODEL_PATH, model_sha256=sha256(model), frame_interval=args.frame_interval,
                          time_basis="PTS shifted to first frame, seconds", imu="unavailable for RGB video",
                          calibration="ios/HorusEyes/Config.swift", replay_delivery_delay_s=0,
                          observation_geometry="65-degree nominal horizontal field of view",
                          ttc_parameters="ios/HorusEyes/Config.swift and Kinematics/KinematicsEngine.swift",
                          audio_basis="simulated rendered cue intervals")
            with NativeReplay() as native:
                settings = native.parameters()
                settings["pchip_knots_raw_cm"] = json.dumps(settings["pchip_knots_raw_cm"])
                params.update(settings)
                for config in configurations:
                    variant = config if study == 1 else config.split("_")[1]
                    threshold = settings["warning_cm"]
                    extra = {}
                    if config == "B0*":
                        dev_annotation = development / "annotations.xlsx"
                        if not dev_annotation.is_file():
                            if len(configurations) == 1:
                                raise ValueError(f"B0_star cần tập development và nhãn tại {dev_annotation}")
                            sheets["Summary"].append(dict(configuration=config, status="development_required"))
                            continue
                        dev_dir = directory / "dev"
                        dev_dir.mkdir()
                        dev = prepare_set(development / "videos", dev_dir, engine, args.frame_interval)
                        attach_labels(dev, load_labels(dev_annotation, names))
                        threshold, target, matched = fit_threshold(native, dev, segments, threshold)
                        extra = dict(development_annotation_sha256=sha256(dev_annotation),
                                     development_target_recall=target, development_baseline_recall=matched)
                        sheets["Parameters"].extend(dict(config=config, development_video=name,
                                                          video_sha256=clip["video_sha256"], **extra)
                                                    for name,clip in dev.items())
                    frames = {name: native.run(variant, segment, threshold) for name,segment in segments.items()}
                    for name, segment in segments.items():
                        sheets["Frame Data"].extend(frame_export(config, segment, frames[name]))
                        sheets["Parameters"].append(dict(config=config, input_video=name, threshold_cm=threshold,
                            video_sha256=segment["video_sha256"], source_fps=segment["source_fps"],
                            budget_enabled=variant.startswith("B3"), quality_enabled=variant.startswith("B3") and variant != "B3-Q",
                            verified_termination=variant.startswith("B3") and variant != "B3-S", **params, **extra))
                    if study == 1:
                        study_one(config, segments, threshold, frames, sheets)
                    else:
                        study_four(config, variant, segments, frames, sheets)
        if study == 4:
            sheets["Summary"] = [dict(comparison=row.get("comparison", row["configuration"]), **{
                k:v for k,v in row.items() if k != "comparison"}) for row in sheets["Summary"]]
        charts = (("recall", "Timely-warning recall"), ("false_per_minute", "False episodes per minute"),
                  ("mean_lead_s", "Mean warning lead time (s)")) if study == 1 else (
                  ("incorrect_directions", "Incorrect directions"), ("false_safe", "False-safe outcomes"),
                  ("incorrect_termination", "Incorrect terminations"), ("correct_timely", "Timely terminations"))
        empty_headers = {
            "Events": "configuration segment event onset_s end_s deadline_s warning_s outcome lead_s",
            "False Alerts": "configuration segment start_s end_s",
            "Quality": "configuration video timestamp q luminance laplacian_variance reference_hazard direction incorrect",
            "Termination": "configuration video timestamp a h n s e state reason reference_state termination_latency_s",
        }
        for name, columns in empty_headers.items():
            if name in sheets and not sheets[name]:
                sheets[name] = pd.DataFrame(columns=columns.split())
        write_workbook(output, sheets, charts if len(configurations) > 1 else ())
    except (ValueError, OSError, RuntimeError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Thí nghiệm {study:02}: {exc}\n")
    print(output)
