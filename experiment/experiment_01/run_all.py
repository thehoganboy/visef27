"""Chạy bảy cấu hình trên cùng các frame."""

from pathlib import Path
import sys

# Chạy trực tiếp từ mọi thư mục hoặc gọi bằng python -m.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from experiment.common.evaluation import run, VARIANTS

# Đường dẫn dữ liệu và kết quả, tính từ gốc kho mã.
VIDEO_DIR = "data/experiment_01/videos"
ANNOTATION_FILE = "data/experiment_01/annotations/annotations.xlsx"
OUTPUT_FILE = "data/experiment_01/results/Experiment_01_Comparison.xlsx"

# Lấy một khung hình mỗi FRAME_INTERVAL khung hình của video gốc.
FRAME_INTERVAL = 1

if __name__ == "__main__":
    run(1, VARIANTS, (VIDEO_DIR, ANNOTATION_FILE, OUTPUT_FILE, FRAME_INTERVAL))
