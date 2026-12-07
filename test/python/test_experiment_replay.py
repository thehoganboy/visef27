"""Recorded-input protocol smoke test using explicitly synthetic regression fixtures."""

import csv
import json
import shutil
import subprocess
import sys

import pytest

from experiment.common.protocol import sha256


def clip(root, name, condition, distance_at, *, part=None, offset=0):
    times = [round(offset + i * 0.05, 3) for i in range(40)]
    width, height = 36, 28
    path = root / f"{name}.jsonl"
    with path.open("w", encoding="utf-8") as output:
        for index, time in enumerate(times):
            near = distance_at(index)
            depth = [near if 12 <= x < 24 and 4 <= y < 18 else 250
                     for y in range(height) for x in range(width)]
            row = {"capture_s": time, "delivery_s": time + 0.01, "source": "lidar",
                   "width": width, "height": height, "camera_width": 360, "camera_height": 480,
                   "focal_px": 340, "center_px": 180, "depth": depth,
                   "confidence": [2] * (width * height), "luminance": 100, "laplacian_variance": 75,
                   "yaw_rad_s": 0, "invalid": condition == "degraded" and index >= 8}
            output.write(json.dumps(row) + "\n")
    return {"id": name, "frames": path.name, "sha256": sha256(path), "condition": condition, "part": part,
            "start_s": times[0], "end_s": round(times[-1] + 0.02, 3)}


def manifest(root, study, segments):
    (root / "manifest.json").write_text(json.dumps({
        "schema": 1, "study": study,
        "provenance": {"kind": "synthetic-fixture", "origin": "test_experiment_replay.py",
                       "annotation_protocol": "Fixed synthetic regression inputs"},
        "segments": segments,
    }), encoding="utf-8")


def rows(path):
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def run(module, dataset, out):
    subprocess.run([sys.executable, "-m", f"experiment.{module}.run", "--dataset", str(dataset),
                    "--out", str(out)], check=True)


@pytest.mark.skipif(not shutil.which("swiftc"), reason="Native replay requires swiftc")
def test_both_replay_commands(tmp_path):
    first = tmp_path / "one"
    dev = first / "development"
    dev.mkdir(parents=True)
    for dataset, name, offset in ((first, "eval", 1), (dev, "dev", 3)):
        segment = clip(dataset, name, "normal", lambda i: 25 if i < 16 else 250, offset=offset)
        segment["hazards"] = [{"id": name, "onset_s": offset, "deadline_s": offset + 0.4, "reference_s": offset + 0.6}]
        segment["negative"] = [[offset + 1.7, offset + 1.9]]
        manifest(dataset, "experiment_01", [segment])
    out_one = tmp_path / "out-one"
    run("experiment_01", first, out_one)
    summaries = rows(out_one / "summary.csv")
    assert len(summaries) == 7
    assert next(r for r in summaries if r["configuration"] == "B3")["TP"] == "1"
    assert all((out_one / p).stat().st_size for p in ("recall.png", "audio_budget.csv", "false_alerts.csv"))
    assert json.loads((out_one / "provenance.json").read_text())["inputs"][0]["kind"] == "synthetic-fixture"

    fourth = tmp_path / "four"
    fourth.mkdir()
    quality = clip(fourth, "quality", "normal", lambda i: 25 if i < 8 else 250, part="4A", offset=1)
    quality["reference"] = [{"start_s": 1, "end_s": 1.4, "hazard": True, "directions": ["stop"]},
                            {"start_s": 1.4, "end_s": 2.96, "hazard": False, "directions": ["forward"]}]
    labeled = []
    for condition in ("remaining", "avoided", "degraded"):
        segment = clip(fourth, condition, condition,
                       lambda i: 25 if i < 8 or (condition == "remaining" and i != 8) else 250,
                       part="4B", offset=1)
        segment.update(assessment_s=1.4, deadline_s=2.8)
        labeled.append(segment)
    manifest(fourth, "experiment_04", [quality, *labeled])
    out_four = tmp_path / "out-four"
    run("experiment_04", fourth, out_four)
    table = {row["condition"]: row for row in rows(out_four / "table_6.csv")}
    assert table["remaining"]["B2"] == "1" and table["remaining"]["B3"] == "0"
    assert table["avoided"]["B3"] == "1"
    assert table["degraded"]["B3"] == "1"
    assert (out_four / "termination.png").stat().st_size > 0


def test_event_scoring_matches_each_onset_at_most_once_and_groups_false_episodes():
    from experiment.experiment_01.run import score

    class FixtureReplay:
        @staticmethod
        def run(*_):
            return [
                {"timestamp": 1.1, "rendered": [[1.0, 1.05]], "rendered_mode": 0, "occupancy_percent": 0.5,
                 "suppressed": 0, "preemptions": 0, "overrides": 0},
                {"timestamp": 4.1, "rendered": [[4.0, 4.05]], "rendered_mode": 0, "occupancy_percent": 1,
                 "suppressed": 0, "preemptions": 0, "overrides": 0},
                {"timestamp": 4.7, "rendered": [[4.6, 4.65]], "rendered_mode": 0, "occupancy_percent": 1.5,
                 "suppressed": 1, "preemptions": 0, "overrides": 0},
                {"timestamp": 7.2, "rendered": [[7.1, 7.15]], "rendered_mode": 2, "occupancy_percent": 2,
                 "suppressed": 1, "preemptions": 0, "overrides": 0},
            ]

    sample = {"id": "test", "start_s": 0, "end_s": 10, "negative": [[3, 9]],
              "hazards": [{"id": "earlier-deadline", "onset_s": 0.8, "deadline_s": 1.2, "reference_s": 1.8},
                          {"id": "later-deadline", "onset_s": 0.9, "deadline_s": 1.4, "reference_s": 1.9}]}
    summary, events, false, audio = score(FixtureReplay(), "B3", {"test": sample}, 150)
    assert (summary["TP"], summary["FN"], summary["false_episodes"]) == (1, 1, 1)
    assert events[0]["lead_s"] == pytest.approx(0.8) and events[1]["warning_s"] is None
    assert (false[0]["start_s"], false[0]["end_s"]) == (4, 4.65)
    assert summary["occupancy_percent"] == pytest.approx(2)
    assert audio[-1]["suppressed"] == 1
