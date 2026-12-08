"""So sánh từng cặp cấu hình trên cùng video."""

from pathlib import Path
import sys

# Chạy trực tiếp từ mọi thư mục hoặc gọi bằng python -m.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from experiment.common.evaluation import run, VARIANTS_04

# Đường dẫn dữ liệu và kết quả, tính từ gốc kho mã.
VIDEO_DIR = "data/experiment_04/videos"
ANNOTATION_FILE = "data/experiment_04/annotations/annotations.xlsx"
OUTPUT_FILE = "data/experiment_04/results/Experiment_04_Comparison.xlsx"

# Lấy một khung hình mỗi FRAME_INTERVAL khung hình của video gốc.
FRAME_INTERVAL = 1

if __name__ == "__main__":
    run(4, VARIANTS_04, (VIDEO_DIR, ANNOTATION_FILE, OUTPUT_FILE, FRAME_INTERVAL))
