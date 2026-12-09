"""Tạo mẫu nhập nhãn, giữ các bảng dữ liệu trống để người chấm điền."""

import pandas as pd

from experiment.common.evaluation import COLUMNS
from experiment.common.excel_export import write_workbook
from experiment.common.protocol import ROOT


def main():
    instructions = [
        ("video", "Đường dẫn tương đối từ videos, ví dụ hazard/clip.mp4."),
        ("Mốc thời gian", "Giây, lấy PTS của frame đầu làm mốc 0. Chọn mốc kết thúc trong các frame đã lấy mẫu."),
        ("reference_state", "hazard, clear hoặc unknown. Điền bằng nhãn độc lập."),
        ("Events", "Mỗi vật cản có event_id duy nhất. onset_s ≤ deadline_s ≤ end_s. reference_cm có thể để trống."),
        ("Negative", "Chỉ ghi khoảng đã kiểm tra không có nguy cơ. Khoảng không được chồng với Events."),
        ("Quality", "condition: normal_light, mild_motion, strong_motion hoặc low_light. Hướng left|right|forward|stop, có thể để trống."),
        ("Termination", "condition: remaining_hazard, cleared_hazard hoặc degraded_observation. assessment_s là mốc bắt đầu đánh giá."),
        ("hazard_remains", "Dùng yes, no hoặc unknown. Với cleared_hazard, clearance_s = assessment_s."),
        ("degraded_start_s", "Với degraded_observation, ghi toàn bộ khoảng suy giảm và đặt assessment_s = degraded_start_s."),
        ("deadline_s", "Hạn cảnh báo hoặc ngắt do người chấm thiết lập trước khi chạy."),
    ]
    for study, names in ((1, ("Events", "Negative")), (4, ("Quality", "Termination"))):
        sheets = {name: pd.DataFrame(columns=COLUMNS[name].split()) for name in names}
        sheets["Instructions"] = pd.DataFrame(instructions, columns=["Trường", "Cách điền"])
        write_workbook(ROOT / f"data/experiment_{study:02}/annotations/annotation_template.xlsx", sheets)


if __name__ == "__main__":
    main()
