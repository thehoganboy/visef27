"""Shared native replay and output helpers for the registered experiments."""

import csv
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
PRODUCTION = ROOT / "ios" / "HorusEyes"
REPLAY_SOURCE = Path(__file__).with_name("Replay.swift")
SWIFT_SOURCES = [
    "Config.swift",
    "Math/PchipInterpolator.swift",
    "Vision/DepthFrame.swift",
    "Vision/SpatialObservation.swift",
    "Vision/MetricSpatialObservation.swift",
    "Vision/MetricObstacleTracker.swift",
    "Kinematics/KinematicsEngine.swift",
    "UI/DirectionalAdvisory.swift",
    "Budget/AuditoryBudgetManager.swift",
    "Budget/WarningPolicy.swift",
]

def configure_cli_output():
    # Giữ thông báo tiếng Việt khi lệnh được gọi qua pipe hoặc chuyển hướng.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_dataset(root, study):
    root = root.resolve()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"Missing {manifest_path}. See data/README.md for input schemas.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["schema"] != 1 or manifest["study"] != study:
        raise ValueError(f"Expected schema 1 and study {study}")
    if manifest["provenance"]["kind"] not in {"recorded", "synthetic-fixture"}:
        raise ValueError("Declare recorded or synthetic-fixture provenance")
    for field in ("origin", "annotation_protocol"):
        if not manifest["provenance"].get(field):
            raise ValueError(f"Missing provenance field {field}")
    segments = {}
    for item in manifest["segments"]:
        key = item["id"]
        if key in segments:
            raise ValueError(f"Duplicate segment {key}")
        path = (root / item["frames"]).resolve()
        if not path.is_relative_to(root) or not path.is_file() or sha256(path) != item["sha256"]:
            raise ValueError(f"Recording path or checksum failed for {key}")
        if item["end_s"] <= item["start_s"]:
            raise ValueError(f"Invalid time range for {key}")
        segments[key] = {**item, "path": path}
    if not segments:
        raise ValueError("Dataset has no segments")
    manifest["_sha256"] = sha256(manifest_path)
    return manifest, segments


class NativeReplay:
    def __enter__(self):
        swift = shutil.which("swiftc")
        if swift is None:
            raise ValueError("swiftc is required to compile the shared production replay")
        self.directory = tempfile.TemporaryDirectory(prefix="vampior-replay-")
        self.binary = Path(self.directory.name) / "replay"
        if shutil.which("cmd.exe"):
            self.binary = self.binary.with_suffix(".exe")
        sources = [PRODUCTION / source for source in SWIFT_SOURCES]
        sources.append(REPLAY_SOURCE)
        try:
            subprocess.run([swift, "-O", *map(str, sources), "-o", str(self.binary)], check=True)
        except BaseException:
            self.directory.cleanup()
            raise
        return self

    def __exit__(self, *_):
        self.directory.cleanup()

    def parameters(self):
        return json.loads(subprocess.check_output([str(self.binary), "--parameters"]))

    def run(self, configuration, segment, threshold=150):
        with segment["path"].open("rb") as recording, tempfile.TemporaryFile(mode="w+b") as output:
            subprocess.run([str(self.binary), configuration, str(threshold)], stdin=recording, stdout=output, check=True)
            output.seek(0)
            frames = [json.loads(row) for row in output]
        if not frames:
            raise ValueError(f"No replay frames for {segment['id']}")
        if frames[0]["timestamp"] < segment["start_s"] or frames[-1]["timestamp"] > segment["end_s"]:
            raise ValueError(f"Frame timestamps exceed labeled duration for {segment['id']}")
        return frames


def write_csv(out, name, rows, fields=None):
    with (out / name).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields or list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def save_provenance(out, manifests, configurations, **protocol):
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True)
    result = {
        "commit": commit,
        "dirty_checkout": bool(dirty),
        "inputs": [{"manifest_sha256": m["_sha256"], **m["provenance"]} for m in manifests],
        "configurations": configurations,
        "audio_basis": "native scheduled PCM envelope in replay, excluding user earcons",
        **protocol,
    }
    (out / "provenance.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


def chart(out, name, labels, series, ylabel):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(max(6, len(labels) * 1.25), 3.8), layout="constrained")
    width = 0.8 / len(series)
    for index, (label, values) in enumerate(series.items()):
        positions = [x + (index - (len(series) - 1) / 2) * width for x in range(len(labels))]
        ax.bar(positions, [float("nan") if v is None else v for v in values], width, label=label)
    ax.set_xticks(range(len(labels)), labels, rotation=15 if len(labels) > 3 else 0)
    ax.set_ylabel(ylabel)
    if len(series) > 1:
        ax.legend()
    ax.grid(axis="y", alpha=0.2)
    ax.set_axisbelow(True)
    fig.savefig(out / name, dpi=180)
    plt.close(fig)


def cue_intervals(frames, *, warnings_only):
    for frame in frames:
        for begin, end in frame["rendered"]:
            if not warnings_only or frame.get("rendered_mode") in {0, 1}:
                yield begin, end
