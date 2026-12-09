"""Đọc video theo thời gian trình chiếu của container."""

import math
from pathlib import Path
import struct

FORMATS = {".mp4", ".mov", ".avi", ".mkv"}


def discover(root: Path):
    if not root.is_dir():
        raise ValueError(f"Không tìm thấy thư mục video: {root}")
    videos = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in FORMATS)
    if not videos:
        raise ValueError(f"Chưa có video MP4, MOV, AVI hoặc MKV trong {root}")
    return videos


def display_rotation(frame):
    if hasattr(frame, "rotation"):
        return frame.rotation
    # Các bản PyAV cũ cung cấp ma trận xoay qua side data.
    for item in frame.side_data:
        if item.type.name == "DISPLAYMATRIX":
            a, b = struct.unpack_from("=ii", bytes(item))
            return round(-math.degrees(math.atan2(b, a)))
    return 0


def decode(path, interval):
    import av
    import numpy as np

    try:
        with av.open(str(path)) as container:
            if not container.streams.video:
                raise ValueError("Không có luồng hình ảnh")
            stream = container.streams.video[0]
            fps = float(stream.average_rate) if stream.average_rate else None
            origin = previous = None
            for index, frame in enumerate(container.decode(stream)):
                if frame.pts is None or frame.time_base is None:
                    raise ValueError(f"Frame {index} thiếu PTS")
                pts = frame.pts * frame.time_base
                if previous is not None and pts <= previous:
                    raise ValueError(f"PTS không tăng tại frame {index}")
                origin = pts if origin is None else origin
                previous = pts
                if index % interval:
                    continue
                rotation = display_rotation(frame) % 360
                if rotation % 90:
                    raise ValueError(f"Góc xoay {rotation}° chưa được hỗ trợ")
                image = None if frame.is_corrupt else np.ascontiguousarray(
                    np.rot90(frame.to_ndarray(format="bgr24"), rotation // 90)
                )
                width, height = (frame.height, frame.width) if rotation in (90, 270) else (frame.width, frame.height)
                yield index, float(pts - origin), int(frame.pts), str(frame.time_base), fps, width, height, image
    except (av.FFmpegError, OSError, ValueError) as exc:
        raise ValueError(f"Không đọc được {path}: {exc}") from exc
