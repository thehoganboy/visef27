"""Ước lượng 11 mốc cự ly MiDaS và kiểm định theo mục II.2.5 của BC.FINAL."""

import argparse
from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np
from scipy.interpolate import PchipInterpolator

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from experiment.common.protocol import configure_cli_output
from python.config import CALIBRATION_NODES, DEMO_MODEL_PATH
from python.depth_engine import DepthEstimator

NYU = ROOT / "data/external/NYU_Depth_v2"
DISTANCES = tuple(float(cm) for _, cm in CALIBRATION_NODES)
ZONE_NAMES = ("Critical", "Danger", "Warning", "Clear")
ZONE_THRESHOLDS_CM = (30, 70, 150)
EVALUATION_POINTS = 2_585


def digest(data):
    return hashlib.sha256(data).hexdigest()


def manifest(folder, count):
    path = folder / "manifest.csv"
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    ids = {r["id_zero_based"] for r in rows}
    scenes = {r["scene"] for r in rows}
    if len(rows) != count or len(ids) != count or "" in scenes or None in scenes:
        raise ValueError(f"{path}: cần {count} cặp duy nhất và mã cảnh hợp lệ")
    return rows, ids, scenes, digest(path.read_bytes())


def read_image(folder, row, kind, mode):
    name = row[f"{kind}_file"]
    if Path(name).name != name:
        raise ValueError(f"Tên ảnh trong manifest không hợp lệ: {name}")
    path = folder / name
    data = path.read_bytes()
    if digest(data) != row[f"{kind}_sha256"]:
        raise ValueError(f"SHA-256 của {path} không khớp manifest")
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), mode)
    if image is None:
        raise ValueError(f"Không giải mã được {path}")
    return image


def samples(folder, rows, estimator, stride, depth_cm_per_unit):
    lo, hi = min(DISTANCES), max(DISTANCES)
    for index, row in enumerate(rows, 1):
        rgb = read_image(folder, row, "rgb", cv2.IMREAD_COLOR)
        depth = read_image(folder, row, "depth", cv2.IMREAD_UNCHANGED)
        if depth.dtype != np.uint16 or depth.shape != rgb.shape[:2]:
            raise ValueError(f"Cặp RGB–depth không hợp lệ: {row['id_zero_based']}")
        # Giữ cùng tọa độ cho dự đoán MiDaS và độ sâu Kinect.
        raw = cv2.resize(estimator.infer_disparity(rgb), depth.shape[::-1], interpolation=cv2.INTER_LINEAR)
        raw = raw[::stride, ::stride]
        cm = depth[::stride, ::stride].astype(np.float64) * depth_cm_per_unit
        valid_ref = np.isfinite(cm) & (cm >= lo) & (cm <= hi)
        if index % 50 == 0 or index == len(rows):
            print(f"{folder.name}: {index}/{len(rows)}", flush=True)
        yield raw[valid_ref], cm[valid_ref]


def fit_knots(frame_samples, min_points, min_images):
    batches = defaultdict(list)
    observed_distances = []
    for raw, cm in frame_samples:
        if cm.size:
            observed_distances.append((float(cm.min()), float(cm.max())))
        valid = np.isfinite(raw) & (raw > 0)
        for target in DISTANCES:
            # Dùng trung vị quanh từng cự ly để giảm ảnh hưởng ngoại lệ.
            tolerance = max(2.0, 0.05 * target)
            in_band = raw[valid & (np.abs(cm - target) <= tolerance)]
            if in_band.size:
                batches[target].append(in_band)

    knots = []
    last = -np.inf
    for target in DISTANCES:
        groups = batches[target]
        count = sum(group.size for group in groups)
        candidate = float(np.median(np.concatenate(groups))) if count else None
        if count < min_points or len(groups) < min_images:
            status = "insufficient_support"
        elif candidate <= last:
            status = "nonmonotone"
        else:
            last = candidate
            status = "fitted"
        knots.append(dict(reference_cm=target, tolerance_cm=max(2.0, 0.05 * target),
                          kinect_pixels=count, images=len(groups), median_raw=candidate,
                          pchip_raw=candidate if status == "fitted" else None, status=status))
    depth_range = None
    if observed_distances:
        depth_range = [min(x[0] for x in observed_distances), max(x[1] for x in observed_distances)]
    return knots, depth_range


def zones(distances):
    return np.searchsorted(ZONE_THRESHOLDS_CM, distances, side="right")


def evaluate(frame_samples, fitted, points, seed):
    frames = list(frame_samples)
    raw = np.concatenate([r for r, _ in frames])
    reference = np.concatenate([z for _, z in frames])
    # Chọn điểm chỉ theo độ sâu tham chiếu. Dự đoán thiếu vẫn được đếm.
    count = min(points, len(reference))
    if count == 0:
        raise ValueError("Tập thử nghiệm không có điểm Kinect hợp lệ trong miền 13–350 cm")
    selected = np.random.default_rng(seed).choice(len(reference), size=count, replace=False)
    raw, reference = raw[selected], reference[selected]
    curve = PchipInterpolator([row["pchip_raw"] for row in fitted],
                              [row["reference_cm"] for row in fitted], extrapolate=False)
    prediction = np.full(count, np.nan)
    usable_input = np.isfinite(raw) & (raw > 0)
    prediction[usable_input] = curve(raw[usable_input])
    valid = np.isfinite(prediction)
    matrix = np.zeros((4, 5), dtype=np.int64)
    predicted_zone = np.full(count, 4, dtype=np.int64)
    predicted_zone[valid] = zones(prediction[valid])
    np.add.at(matrix, (zones(reference), predicted_zone), 1)
    errors = prediction[valid] - reference[valid]
    out = dict(requested_points=points, evaluated_points=count, available_reference_points=sum(len(z) for _, z in frames),
               valid_predictions=int(valid.sum()), invalid_predictions=int((~valid).sum()),
               valid_fraction=float(valid.mean()), mae_cm=float(np.abs(errors).mean()) if errors.size else None,
               rmse_cm=float(np.sqrt(np.square(errors).mean())) if errors.size else None,
               near_points=int((reference < 70).sum()), near_predicted_clear=int(matrix[:2, 3].sum()),
               recall_by_zone={name: float(matrix[i, i] / matrix[i].sum()) if matrix[i].sum() else None
                               for i, name in enumerate(ZONE_NAMES)})
    return matrix, out


def write_csv(path, fieldnames, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    configure_cli_output()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calibration", type=Path, default=NYU / "NYU_hieu_chuan")
    parser.add_argument("--test", type=Path, default=NYU / "NYU_thu_nghiem")
    parser.add_argument("--out", type=Path, default=NYU / "PCHIP_results")
    parser.add_argument("--stride", type=int, default=8, help="Khoảng lấy mẫu pixel trên mỗi trục")
    parser.add_argument("--depth-cm-per-unit", type=float, default=0.1, help="Số cm cho một đơn vị ảnh depth uint16")
    parser.add_argument("--min-points", type=int, default=30)
    parser.add_argument("--min-images", type=int, default=3)
    parser.add_argument("--points", type=int, default=EVALUATION_POINTS)
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()
    calib, test, out = (ROOT / p for p in (args.calibration, args.test, args.out))
    try:
        if min(args.stride, args.min_points, args.min_images, args.points) < 1 or args.seed < 0:
            raise ValueError("Bước lấy mẫu, ngưỡng hỗ trợ và số điểm phải dương; seed không âm")
        if not np.isfinite(args.depth_cm_per_unit) or args.depth_cm_per_unit <= 0:
            raise ValueError("Hệ số chuyển đổi depth sang cm phải hữu hạn và dương")
        if out.exists():
            raise ValueError(f"Thư mục kết quả đã tồn tại: {out}. Dùng --out để tạo lần chạy mới.")
        cal_rows, cal_ids, cal_scenes, cal_hash = manifest(calib, 450)
        test_rows, test_ids, test_scenes, test_hash = manifest(test, 204)
        if cal_ids & test_ids or cal_scenes & test_scenes:
            raise ValueError("Hai tập NYU trùng cảnh hoặc mã ảnh")
        reference_report = [(raw, cm) for raw, cm in CALIBRATION_NODES]
        result = {"source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                  "model": DEMO_MODEL_PATH, "model_sha256": digest((ROOT / DEMO_MODEL_PATH).read_bytes()),
                  "calibration_manifest_sha256": cal_hash, "test_manifest_sha256": test_hash,
                  "calibration_images": len(cal_rows), "test_images": len(test_rows),
                  "calibration_scenes": len(cal_scenes), "test_scenes": len(test_scenes),
                  "stride_px": args.stride, "depth_cm_per_unit": args.depth_cm_per_unit, "seed": args.seed,
                  "min_points_per_knot": args.min_points, "min_images_per_knot": args.min_images,
                  "band_rule": "max(2 cm, 5% of reference distance)",
                  "existing_application_knots_raw_cm": reference_report}

        estimator = DepthEstimator()
        options = (estimator, args.stride, args.depth_cm_per_unit)
        knots, reference_range = fit_knots(samples(calib, cal_rows, *options), args.min_points, args.min_images)
        fitted = [row for row in knots if row["status"] == "fitted"]
        result.update(calibration_sample_range_cm=reference_range, fitted_knots=len(fitted),
                      full_calibration=len(fitted)==len(DISTANCES),
                      fitted_raw_domain=[fitted[0]["pchip_raw"], fitted[-1]["pchip_raw"]] if fitted else None)

        # Cố định các mốc trước khi đọc bất kỳ ảnh thử nghiệm nào.
        matrix = None
        if len(fitted) >= 2:
            matrix, result["evaluation"] = evaluate(samples(test, test_rows, *options), fitted, args.points, args.seed)
        out.mkdir(parents=True, exist_ok=False)
        write_csv(out / "knots.csv", list(knots[0]), knots)
        if matrix is not None:
            labels = [*ZONE_NAMES, "Invalid"]
            write_csv(out / "confusion_matrix.csv", ["Reference", *labels],
                      [dict(Reference=name, **dict(zip(labels, matrix[i].tolist())))
                       for i, name in enumerate(ZONE_NAMES)])
        (out / "provenance.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(2, f"Hiệu chuẩn NYU: {error}\n")
    print(f"Đủ bằng chứng cho {len(fitted)}/{len(knots)} mốc. Kết quả: {out}")


if __name__ == "__main__":
    main()
