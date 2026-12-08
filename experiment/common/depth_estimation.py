"""Chuẩn bị tensor MiDaS để replay dùng bộ xử lý Swift của ứng dụng."""

import json
import math

import numpy as np

from experiment.common.protocol import sha256
from experiment.common.video_loader import decode


def image_quality(image):
    # Đo Y và phương sai Laplacian bằng cùng bước lấy mẫu với ứng dụng.
    height, width = image.shape[:2]
    step = max(1, max(width, height) // 64)
    y, x = np.ix_(np.arange(1, height - 1, step), np.arange(1, width - 1, step))
    if not y.size or not x.size:
        return None, None
    weights = np.array([0.0722, 0.7152, 0.2126])
    center = image[y, x] @ weights
    lap = ((image[y - 1, x] @ weights) + (image[y + 1, x] @ weights)
           + (image[y, x - 1] @ weights) + (image[y, x + 1] @ weights) - 4 * center)
    return float(center.mean()), float(lap.var())


def prepare(path, target, engine, interval):
    samples = []
    with target.open("w", encoding="utf-8") as output:
        for index, time, pts, time_base, fps, width, height, image in decode(path, interval):
            luma, variance = image_quality(image) if image is not None else (None, None)
            invalid = image is None or min(width, height) < 3
            disparity = [None] * (48 * 64)
            if not invalid:
                try:
                    # iOS lấy mỗi điểm thứ tư trên tensor 256 × 192.
                    disparity = engine.infer_disparity(image)[::4, ::4].ravel().tolist()
                except RuntimeError as exc:
                    if str(exc) != "Invalid MiDaS output tensor":
                        raise
                    invalid = True
            row = dict(capture_s=time, delivery_s=time, source="midas", width=48, height=64,
                       camera_width=width, camera_height=height, center_px=width / 2,
                       focal_px=width / (2 * math.tan(math.radians(32.5))), depth=disparity,
                       yaw_rad_s=0, luminance=luma, laplacian_variance=variance, invalid=invalid)
            output.write(json.dumps(row, allow_nan=False, separators=(",", ":")) + "\n")
            samples.append(dict(source_frame=index, timestamp=time, pts=pts, time_base=time_base,
                                source_fps=fps, invalid_frame=invalid))
    if len(samples) < 2:
        raise ValueError(f"{path}: cần ít nhất hai frame có thời gian khác nhau sau lấy mẫu")
    return dict(path=target, start_s=0.0, end_s=samples[-1]["timestamp"], samples=samples,
                video_sha256=sha256(path), source_fps=samples[0]["source_fps"])
