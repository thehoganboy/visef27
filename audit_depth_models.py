"""Audit every registered asset and measure real inference on one versioned photograph."""
import argparse
import json
import platform
import time
import cv2
import numpy as np
import onnxruntime
from model_integrity import MANIFEST, ROOT, ResearchDepthModel, sha256


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='reports/HE-003-model-audit.json')
    a = parser.parse_args()
    fixture = ROOT/'tests/fixtures/he003/astronaut.png'
    image = cv2.imread(str(fixture))
    result = dict(input_sha256=sha256(fixture), manifest_sha256=sha256(MANIFEST),
                  input_source='https://raw.githubusercontent.com/scikit-image/scikit-image/v0.21.0/skimage/data/astronaut.png',
                  data_kind='real photograph, no depth ground truth', host=platform.platform(),
                  python=platform.python_version(), numpy=np.__version__, onnxruntime=onnxruntime.__version__,
                  opencv=cv2.__version__, trials=10, warmup=1, threads=2, models={},
                  native_android='NOT_RUN: no device',
                  native_ios='NOT_RUN: no approved Core ML artifact/device')
    for identity in json.loads(MANIFEST.read_text())['models']:
        try:
            model = ResearchDepthModel(identity)
            model.infer(image)
            times = []
            for _ in range(10):
                start = time.perf_counter_ns()
                raw = model.infer(image)
                times.append((time.perf_counter_ns()-start)/1e6)
            result['models'][identity] = dict(status='PASS_REAL_INFERENCE',
                raw_min=float(raw.min()),raw_max=float(raw.max()),
                latency_ms_p50=float(np.percentile(times,50)),latency_ms_p95=float(np.percentile(times,95)),
                calibration_compatibility='UNVERIFIED')
        except Exception as error:
            result['models'][identity] = dict(status='INVALID',reason=str(error))
    (ROOT/a.output).write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))


if __name__ == '__main__': main()
