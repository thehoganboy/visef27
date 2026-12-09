"""So sánh chỉ dẫn trước/sau trên cùng dữ liệu LiDAR tổng hợp."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest
from experiment.common import protocol

BASELINE = "d51ddec021db65507864cc8007646182b4712b75"


@pytest.mark.skipif(not shutil.which("swiftc"), reason="Native replay requires swiftc")
def test_guidance_before_after(tmp_path, monkeypatch):
    sources = tmp_path / "baseline"
    for relative in protocol.SWIFT_SOURCES:
        target = sources / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(subprocess.check_output(
            ["git", "show", f"{BASELINE}:ios/HorusEyes/{relative}"], cwd=protocol.ROOT))
    original = protocol.PRODUCTION
    original_replay = protocol.REPLAY_SOURCE
    baseline_replay = tmp_path / "Replay.swift"
    baseline_replay.write_bytes(subprocess.check_output(
        ["git", "show", f"{BASELINE}:experiment/common/Replay.swift"], cwd=protocol.ROOT))

    def dataset(name):
        path = tmp_path / f"{name}.jsonl"
        rows = []
        for i in range(50):
            depth = [250.0] * (48 * 40)
            for y in range(1, 39):
                for x in range(1, 47):
                    if name in {"side", "multiple"} and x < 6:
                        depth[y * 48 + x] = 55
                    if name in {"frontal", "multiple"} and 21 <= x < 27:
                        depth[y * 48 + x] = 95
                    if name == "critical" and 18 <= x < 30:
                        depth[y * 48 + x] = 20
                    if name == "avoidance" and i < 12 and 18 <= x < 30:
                        depth[y * 48 + x] = 35
                    if name == "holes" and (x + 3 * y) % 11 == 0:
                        depth[y * 48 + x] = None
                    if name == "missing":
                        depth[y * 48 + x] = None
            time = 1 + i * .05
            rows.append(dict(capture_s=time, delivery_s=time + .01, source="lidar",
                width=48, height=40, camera_width=360, camera_height=480,
                focal_px=340, center_px=180, depth=depth, confidence=[2]*1920,
                luminance=5 if name == "rotation" else 100, laplacian_variance=1,
                yaw_rad_s=.35 if name in {"rotation", "avoidance"} else 0,
                invalid=False))
        path.write_text("".join(json.dumps(row)+"\n" for row in rows), encoding="utf-8")
        return dict(path=path, id=name, start_s=1, end_s=4)

    scenarios = {name: dataset(name) for name in
                 ("clear", "rotation", "side", "frontal", "avoidance", "multiple", "critical", "missing", "holes")}
    outputs = {}
    for label, directory in (("before", sources), ("after", original)):
        monkeypatch.setattr(protocol, "PRODUCTION", directory)
        monkeypatch.setattr(protocol, "REPLAY_SOURCE", baseline_replay if label == "before" else original_replay)
        with protocol.NativeReplay() as replay:
            outputs[label] = {name: replay.run("B3", segment) for name, segment in scenarios.items()}
    metrics = {}
    for name in scenarios:
        metrics[name] = {}
        for label in ("before", "after"):
            frames = outputs[label][name]
            directions = [row["direction"] for row in frames]
            available = [i for i, value in enumerate(directions) if value in ("forward", "left", "right")]
            metrics[name][label] = dict(
                stop_rate=directions.count("stop")/len(frames),
                insufficient_rate=directions.count("withheld")/len(frames),
                available_rate=len(available)/len(frames),
                false_available=sum(value in ("forward", "left", "right") for value in directions)
                    if name in ("critical", "missing") else 0,
                missed_critical=sum(value != "stop" for value in directions) if name == "critical" else 0,
                recovery_s=next((i*.05-.6 for i in available if i>=12), None) if name=="avoidance" else None,
                direction_changes=sum(a != b for a,b in zip(directions,directions[1:])))
        after = metrics[name]["after"]
        before = metrics[name]["before"]
        assert after["false_available"] == after["missed_critical"] == 0, (name, after)
        if name not in ("critical", "missing"):
            assert after["stop_rate"] <= before["stop_rate"], (name, metrics[name])
            assert after["available_rate"] >= before["available_rate"], (name, metrics[name])
    assert metrics["rotation"]["after"]["available_rate"] > metrics["rotation"]["before"]["available_rate"]
    assert metrics["avoidance"]["after"]["recovery_s"] is not None
    print("GUIDANCE_METRICS " + json.dumps(metrics, sort_keys=True))
