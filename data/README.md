# Research data and fixtures

| Directory | Provenance and usage |
| --- | --- |
| `raw/` | Original controlled-benchmark CSV and JSON from the Phase 01B test harness. Preserve both representations and the original fields. See the [controlled benchmark](../test/benchmarks/benchmark_controlled_p1_f03.py) for units and generation. |
| `calibration/` | PCHIP calibration figures from the desktop research pipeline. Distance is recorded in centimeters. Physical Stereo profiles are acquired on the phone and kept locally. |
| `evaluation/` | Processed benchmark summaries, plots, NYU example images and annotated demo replay. See the [evaluation reports](../report/evaluation) for protocols. |
| `fixtures/demo/` | Recorded RGB images and replay metadata. The desktop replayer and iOS Core ML parity check load these images directly. |
| `fixtures/*.json` | Synthetic expected scenarios for regression tests. Distances are in centimeters and angles in degrees where indicated. |

Keep full NYU and TUM distributions and new field recordings under ignored `data/external/` or `data/local/`. Preserve an external dataset's source, release identifier, checksum, units and test conditions alongside each run. Use approved access-controlled storage for recordings that contain identifiable people. The archived results and fixtures retain their upstream names and bytes.


## Experiment 1 and Experiment 4 inputs

Each dataset directory supplies a UTF-8 manifest.json using schema 1. Set study to experiment_01 or experiment_04. Set provenance.kind to recorded for study evidence or synthetic-fixture for engineering fixtures. Supply provenance.origin and provenance.annotation_protocol. Each segment has a unique id, relative frames path, sha256 of the exact JSONL bytes, and labeled start_s and end_s. Keep participant media and restricted recordings in an access-controlled location. The runners accept that external directory directly.

Each JSONL line records one depth observation. Required fields are capture_s and delivery_s on the same monotonic clock, source (midas, lidar or stereo), width, height, camera_width, camera_height, focal_px, center_px, yaw_rad_s, and the row-major depth array. Null pixels represent missing measurements. MiDaS expects the production 48 × 64 raw disparity grid. LiDAR and Stereo expect centimeters plus a confidence array with values 0–2. Stereo also supplies calibrated, skew_ms and per-pixel sigma_cm. Optional luminance and laplacian_variance are measured in 8-bit luminance units and squared units respectively. Record invalid sensor observations with invalid=true and auto-exposure settling with settling=true. Begin clips before the hazard when the protocol calls for an initial warning. Keep frames through the annotated endpoint so the renderer can account for final cues.

- Experiment 1 segments supply hazards with id, onset_s, deadline_s and reference_s, plus independently labeled negative intervals as [start_s, end_s] pairs. The genuine evaluation corpus requires 240 hazards and 3,600 negative seconds. B0* also requires a separate development manifest with independently identified clips. The runner selects its threshold on development replay and reports achieved recall on evaluation.
- Experiment 4A segments set part to 4A and condition to normal, mild_motion, strong_motion or low_light. Each reference entry supplies start_s, end_s, hazard and acceptable directions chosen from left, right, forward and stop. Each hazard interval counts once. Withheld guidance is recorded separately from wrong directions. False-safe means forward in the clear state during a labeled hazard.
- Experiment 4B segments set part to 4B, condition to remaining, avoided or degraded, and include assessment_s and deadline_s. The trace starts before assessment and includes frames through the deadline. Timely termination means a qualifying state transition by the independent deadline. The reports include whether a warning was active before assessment.

The CSV timestamps are seconds. Lead time uses independently labeled reference_s minus cue onset. Experiment 1 counts each rendered cue onset at most once and counts a false-warning episode across inter-cue gaps of at most two seconds within an annotated negative interval. Replay audio reconstructs rendered envelope intervals from the production scheduler. Use physical acoustic recordings for claims about speaker or headphone output.

## Video và nhãn Excel

Đặt MP4, MOV, AVI hoặc MKV trong các thư mục con của `data/experiment_01/videos/` hoặc `data/experiment_04/videos/`. Sao chép `annotations/annotation_template.xlsx` thành `annotations/annotations.xlsx` rồi điền nhãn đã kiểm tra độc lập. Cột `video` là đường dẫn tương đối từ `videos/`, ví dụ `hazard/clip.mp4`. Thời gian tính bằng giây theo PTS, lấy frame đầu làm mốc 0. Chọn mốc kết thúc trong khoảng các frame được lấy mẫu.

- Thí nghiệm 01 dùng `Events` và `Negative`. B0_star cần tập phát triển độc lập ở `data/experiment_01/development/`, gồm `videos/` và `annotations.xlsx`. Có thể đổi bằng `--development`.
- Thí nghiệm 04 dùng `Quality` và `Termination`. Ô hướng để trống chỉ bỏ phép chấm hướng. Xem các mốc thời gian và giá trị hợp lệ trong sheet `Instructions`.
- Khi thiếu nhãn, workbook xuất dự đoán và để trống chỉ số chưa có cơ sở. RGB dùng MiDaS ONNX FP32 và các quy tắc Swift. Replay RGB thiếu IMU và độ trễ cảm biến thật. LiDAR và Stereo cần luồng JSONL đồng bộ cùng metadata cảm biến hoặc hiệu chuẩn như mô tả ở trên.
- Workbook ghi commit, SHA-256 của video, nhãn và model, FPS và bước lấy mẫu. Dùng từng script độc lập hoặc `run_all.py` để tạo workbook so sánh trong `results/`.

Ngưỡng cự ly, PCHIP và TTC nằm trong [Config.swift](../ios/HorusEyes/Config.swift). [WarningPolicy.swift](../ios/HorusEyes/Budget/WarningPolicy.swift) chứa Y0, V0, Q, ngân sách âm và điều kiện A/H/N/S. Các mốc chất lượng hiện kế thừa cấu hình sản xuất và cần kiểm định trên thiết bị thật.

## Tính lại 11 mốc MiDaS từ NYU

```sh
python scripts/fit_nyu_pchip.py
```

Script đọc hai manifest dưới `data/external/NYU_Depth_v2/`, kiểm tra SHA-256 và yêu cầu 450 cặp hiệu chuẩn, 204 cặp kiểm định cùng các cảnh tách biệt. Script dùng MiDaS FP32 hiện có và quy đổi ảnh depth 16 bit của bản NYU PNG từ mm sang cm. Có thể chỉ định hệ số khác bằng `--depth-cm-per-unit` khi bộ ảnh dùng đơn vị khác.

BC.FINAL mục II.2.5 xác định số ảnh, số mốc, miền cự ly và số điểm kiểm định. Quy tắc tái lập của script là lấy mẫu pixel mỗi 8 điểm trên hai trục, dùng trung vị disparity trong dải quanh mốc, và yêu cầu ít nhất 30 điểm từ 3 ảnh cho mỗi mốc. Những mốc thiếu quan sát hoặc không giữ thứ tự nghịch biến được ghi trạng thái riêng trong `knots.csv`. Sau khi cố định các mốc, script lấy 2.585 điểm tham chiếu độc lập và ghi ma trận nhầm lẫn với cột `Invalid` cho dự đoán ngoài miền nội suy. Các cự ly 30, 70 và 150 cm phân ranh bốn lớp như trong báo cáo.

Kết quả mặc định nằm trong `PCHIP_results/`. Dùng `--out` với thư mục mới cho lần chạy khác. `provenance.json` ghi tham số, checksum của model và dữ liệu, số mốc đo được cùng các chỉ số kiểm định. Script không ghi đè các mốc đang dùng trong ứng dụng.
