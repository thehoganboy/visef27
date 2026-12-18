"""Stage A: actual fixed-image screening, with separate timed pipeline stages."""
import argparse
import json
import platform
from pathlib import Path
import threading
import time
import importlib.metadata
import cv2
import numpy as np
import psutil
from model_integrity import sha256
from research_depth_models import ResearchAdapter


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',choices=['B0','C1'],required=True)
    p.add_argument('--checkpoint',type=Path)
    p.add_argument('--source',type=Path)
    p.add_argument('--images',type=Path,nargs='+',required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--warmup',type=int,default=3)
    p.add_argument('--repeats',type=int,default=20)
    a=p.parse_args()
    if a.warmup<1 or a.repeats<20: raise ValueError('At least one warmup and 20 repetitions required')
    images=[cv2.imread(str(path)) for path in a.images]
    if any(image is None for image in images): raise ValueError('Missing fixed image')
    rss=[]
    stop=threading.Event()
    def sample():
        while not stop.is_set():
            rss.append(psutil.Process().memory_info().rss)
            stop.wait(.01)
    worker=threading.Thread(target=sample,daemon=True)
    before=psutil.Process().memory_info().rss
    worker.start()
    try:
        model=ResearchAdapter(a.model,a.checkpoint,a.source,threads=2)
        after=psutil.Process().memory_info().rss
        values=[]
        fixtures=[]
        for path,image in zip(a.images,images):
            for _ in range(a.warmup): model.infer(image)
            for _ in range(a.repeats):
                result=model.infer(image)
                if not result.validity.all(): raise ValueError('Fixed fixture has invalid predictions')
                values.append(result.latency_ms)
            fixtures.append(dict(path=str(path.resolve()),sha256=sha256(path),input_geometry=result.input_geometry,
                output_geometry=result.output_geometry,depth_cm_range=[float(result.depth_cm.min()),float(result.depth_cm.max())],
                prediction_kind=result.prediction_kind,measurement_basis=result.measurement_basis,calibration_status=result.calibration_status))
        report=dict(status='COMPLETED',stage='A',model_identity=model.identity,fixtures=fixtures,
            warmup_per_fixture=a.warmup,repeats_per_fixture=a.repeats,
            latency_ms={stage:dict(p50=float(np.percentile([v[stage] for v in values],50)),p95=float(np.percentile([v[stage] for v in values],95))) for stage in values[0]},
            rss_bytes=dict(before_adapter=before,after_load=after,sampled_peak=max(rss)),memory_sampling_ms=10,
            environment=dict(platform=platform.platform(),processor=platform.processor(),logical_cpus=psutil.cpu_count(),device='CPU',threads=2,
                packages={k:importlib.metadata.version(k) for k in ('torch','torchvision','numpy','onnxruntime','opencv-contrib-python')}),
            note='Host-only screening; no phone FPS inferred. Native inference remains untested.')
        a.output.parent.mkdir(parents=True,exist_ok=True)
        a.output.write_text(json.dumps(report,indent=2,allow_nan=False)+'\n')
    finally:
        stop.set()
        worker.join()


if __name__=='__main__': main()
