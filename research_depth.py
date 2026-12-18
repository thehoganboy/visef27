"""Capture raw inference and unverified PCHIP projections on a fixed image."""
import argparse
import json
from pathlib import Path
import time

import cv2
import numpy as np

from depth_baseline import project_disparity
from model_integrity import ResearchDepthModel, sha256


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', required=True)
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    image = cv2.imread(str(args.image))
    if image is None:
        parser.error('Input image could not be decoded')
    model = ResearchDepthModel(args.model)
    start = time.perf_counter()
    raw = model.infer(image)
    latency_ms = (time.perf_counter()-start)*1000
    projected, _, _ = project_disparity(raw)
    usable = np.isfinite(raw) & (raw > 0)
    heatmap = np.zeros(raw.shape, np.uint8)
    if usable.any():
        values = raw[usable]
        heatmap[usable] = 255*(values-values.min())/max(1e-6, float(np.ptp(values)))
    metadata = dict(mode='RESEARCH', model_id=model.model_id, calibration_status=model.calibration_status,
                    integrity='VALID', inference='AVAILABLE', image_sha256=sha256(args.image),
                    latency_ms=latency_ms, projected_distance='Unverified PCHIP projection')
    with args.output.open('wb') as stream:
        np.savez_compressed(stream, raw_disparity=raw, heatmap=heatmap, projected_cm=projected,
                            metadata=json.dumps(metadata))
    print(json.dumps(metadata))


if __name__ == '__main__':
    main()
