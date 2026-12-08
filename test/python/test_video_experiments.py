"""Kiểm tra video tổng hợp, PTS, chú thích và workbook Excel."""

import os
import shutil
import subprocess
import sys

import pytest

from experiment.common.protocol import ROOT

av = pytest.importorskip("av")
pd = pytest.importorskip("pandas")
np = pytest.importorskip("numpy")
openpyxl = pytest.importorskip("openpyxl")

from experiment.common.depth_estimation import prepare
from experiment.common.evaluation import COLUMNS
from experiment.common.excel_export import write_workbook
from python.depth_engine import DepthEstimator


def clip(path, offset=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(path), mode="w") as output:
        stream = output.add_stream("mpeg4", rate=10)
        stream.width = 96
        stream.height = 128
        stream.pix_fmt = "yuv420p"
        for i in range(8):
            image = np.full((128, 96, 3), 190 - offset, dtype=np.uint8)
            image[30:80, 20 + i:52 + i, :] = 40 + offset
            frame = av.VideoFrame.from_ndarray(image, format="bgr24")
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)


def test_decode_and_midas_use_sampled_pts(tmp_path):
    video = tmp_path / "video.mp4"
    clip(video)
    result = prepare(video, tmp_path / "video.jsonl", DepthEstimator(), 2)
    assert [row["source_frame"] for row in result["samples"]] == [0, 2, 4, 6]
    assert [row["timestamp"] for row in result["samples"]] == pytest.approx([0, .2, .4, .6])
    assert result["source_fps"] == 10
    assert not any(row["invalid_frame"] for row in result["samples"])


def test_annotation_templates_are_empty_and_editable():
    for study, tabs in (("01", ("Events", "Negative")), ("04", ("Quality", "Termination"))):
        book = openpyxl.load_workbook(ROOT / f"data/experiment_{study}/annotations/annotation_template.xlsx")
        for tab in tabs:
            assert [cell.value for cell in book[tab][1]] == COLUMNS[tab].split()
            assert book[tab].max_row == 1


def test_independent_runner_prints_vietnamese_help_when_redirected():
    runner = ROOT / "experiment/experiment_01/B0.py"
    result = subprocess.run([sys.executable, str(runner), "--help"],
                            env={**os.environ, "PYTHONIOENCODING": "ascii"},
                            capture_output=True, check=True)
    assert "xuất kết quả" in result.stdout.decode("utf-8")


@pytest.mark.skipif(not shutil.which("swiftc"), reason="Native replay requires swiftc")
def test_video_workbooks(tmp_path):
    video = tmp_path / "videos" / "hazard" / "clip.mp4"
    clip(video)
    name = "hazard/clip.mp4"
    annotations = tmp_path / "workbook.xlsx"
    development = tmp_path / "dev"
    clip(development / "videos" / "hazard" / "clip.mp4", offset=17)
    event = dict(video=name, event_id="test-event", onset_s=0.0, end_s=0.35, deadline_s=0.25,
                 obstacle_direction="forward", reference_cm=None, reference_state="hazard")
    labels = {"Events": [event], "Negative": [dict(video=name, start_s=.4, end_s=.65)]}
    write_workbook(annotations, labels)
    write_workbook(development / "annotations.xlsx", labels)

    def invoke(study, script, path, annotation, videos=video.parents[1]):
        subprocess.run([sys.executable, str(ROOT / "experiment" / study / script),
                        "--videos", str(videos), "--annotations", str(annotation), "--output", str(path),
                        "--development", str(development), "--synthetic-fixture"], cwd=tmp_path, check=True)
        return openpyxl.load_workbook(path)

    first = invoke("experiment_01", "run_all.py", tmp_path / "comparison_01.xlsx", annotations)
    assert set(first.sheetnames) == {"Summary", "Video Results", "Events", "Frame Data",
                                    "False Alerts", "Audio Budget", "Parameters"}
    assert first["Events"].max_row == 8
    assert first["Frame Data"].max_row == 57
    assert first["Summary"]._charts
    assert "priority" in [cell.value for cell in first["Audio Budget"][1]]
    parameters = list(first["Parameters"].values)
    assert dict(zip(parameters[0], parameters[1]))["budget_window_s"] == 10

    write_workbook(annotations, {
        "Quality": [dict(video=name, condition="normal_light", start_s=.1, end_s=.65,
                         reference_state="hazard", directions="stop")],
        "Termination": [dict(video=name, condition="remaining_hazard", start_s=0, end_s=.7,
            reference_state="hazard", hazard_remains="yes", assessment_s=.2, clearance_s=None,
            deadline_s=.6, degraded_start_s=None, degraded_end_s=None)],
    })
    # Video không có nhãn vẫn có dữ liệu dự đoán trong cùng workbook.
    shutil.copyfile(video, video.parents[1] / "unlabeled.mp4")
    fourth = invoke("experiment_04", "run_all.py", tmp_path / "comparison_04.xlsx", annotations)
    assert set(fourth.sheetnames) == {"Summary", "Video Results", "Quality", "Termination", "Frame Data", "Parameters"}
    assert fourth["Quality"].max_row > 1 and fourth["Termination"].max_row > 1
    rows = list(fourth["Video Results"].values)
    header = rows[0]
    assert any(dict(zip(header, row)).get("status") == "predictions_only" for row in rows[1:])
