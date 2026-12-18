"""Research-only depth adapters. No output constitutes verified safety evidence."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import cv2
import numpy as np
from model_integrity import ResearchDepthModel, sha256
from calibration_methods import legacy, predict

MANIFEST = Path(__file__).parent/'models/research-manifest.json'


@dataclass
class DepthPrediction:
    model_id: str
    raw: np.ndarray
    depth_cm: np.ndarray
    prediction_kind: str
    measurement_basis: str
    validity: np.ndarray
    input_geometry: list
    output_geometry: list
    preprocessing_identity: str
    latency_ms: dict
    clipped_near: np.ndarray
    clipped_far: np.ndarray
    calibration_status: str = 'UNVERIFIED'


class ResearchAdapter:
    def __init__(self, model_id, checkpoint=None, source=None, threads=2):
        self.model_id = model_id
        self.spec = json.loads(MANIFEST.read_text())[model_id]
        if not self.spec.get('sha256'):
            raise ValueError('Candidate unavailable: no verified checkpoint identity')
        self.preprocessing_identity = hashlib.sha256(json.dumps(self.spec['preprocessing'],sort_keys=True).encode()).hexdigest()
        self.identity = model_id+':'+self.spec['sha256']+':'+self.preprocessing_identity
        if model_id == 'B0':
            frozen=json.loads((Path(__file__).parent/'reports/HE-004/M0.json').read_text())
            if [list(k) for k in legacy()['parameters']] != frozen['parameters']:
                raise ValueError('Baseline PCHIP changed')
            self.identity += ':'+hashlib.sha256(json.dumps(frozen['parameters']).encode()).hexdigest()
            self.model = ResearchDepthModel(self.spec['path'])
            if self.model.spec['sha256'] != self.spec['sha256']:
                raise ValueError('Baseline identity mismatch')
        elif model_id == 'C1':
            if checkpoint is None or sha256(Path(checkpoint)) != self.spec['sha256']:
                raise ValueError('Checkpoint checksum mismatch')
            source = Path(source).resolve()
            revision = subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD'],text=True).strip()
            if revision != self.spec['source_revision']:
                raise ValueError('Upstream source revision mismatch')
            # Also refuse modifications to tracked upstream inference code.
            if subprocess.check_output(['git','-C',str(source),'status','--porcelain','--untracked-files=no'],text=True).strip():
                raise ValueError('Modified upstream source')
            import torch
            torch.set_num_threads(threads)
            self.torch = torch
            sys.path.insert(0,str(source/'metric_depth'))
            from depth_anything_v2.dpt import DepthAnythingV2
            import inspect
            if not Path(inspect.getfile(DepthAnythingV2)).resolve().is_relative_to(source/'metric_depth'):
                raise ValueError('Pinned metric implementation shadowed by another depth package')
            self.model = DepthAnythingV2(encoder='vits',features=64,out_channels=[48,96,192,384],max_depth=20).eval().cpu()
            self.model.load_state_dict(torch.load(checkpoint,map_location='cpu',weights_only=True),strict=True)
        else:
            raise ValueError('Unavailable candidate')

    def infer(self, bgr):
        if bgr is None or bgr.ndim != 3 or bgr.shape[2] != 3:
            raise ValueError('BGR image required')
        h,w = bgr.shape[:2]
        t0 = time.perf_counter_ns()
        if self.model_id == 'B0':
            spec = self.model.spec
            _,_,ih,iw = spec['input_shape']
            p = spec['preprocessing']
            image = cv2.resize(cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB),(iw,ih),interpolation=cv2.INTER_LINEAR).astype(np.float32)
            tensor = ((image*p['scale']-np.array(p['mean'],np.float32))/np.array(p['std'],np.float32)).transpose(2,0,1)[None]
            t1 = time.perf_counter_ns()
            raw_native = self.model.session.run(None,{spec['input_name']:tensor})[0].squeeze()
            t2 = time.perf_counter_ns()
            raw = cv2.resize(raw_native,(w,h),interpolation=cv2.INTER_LINEAR)
            cm,near,far = predict(legacy(),raw)
            geometry = list(tensor.shape)
        else:
            torch = self.torch
            # Pinned official aspect-preserving cubic resize/normalization, 518 lower bound.
            tensor,_ = self.model.image2tensor(bgr,518)
            tensor = tensor.cpu()
            t1 = time.perf_counter_ns()
            with torch.inference_mode():
                raw_tensor = self.model(tensor)
            t2 = time.perf_counter_ns()
            raw_native = raw_tensor[0].numpy().copy()
            raw = torch.nn.functional.interpolate(raw_tensor[:,None],(h,w),mode='bilinear',align_corners=True)[0,0].numpy()
            cm = raw.astype(np.float64)*100
            near = far = np.zeros((h,w),bool)
            geometry = list(tensor.shape)
        t3 = time.perf_counter_ns()
        return DepthPrediction(self.identity,raw_native,cm,self.spec['prediction_kind'],'OPTICAL_AXIS_DEPTH',
            np.isfinite(cm)&(cm>0),geometry,list(cm.shape),self.preprocessing_identity,
            dict(preprocess=(t1-t0)/1e6,inference=(t2-t1)/1e6,postprocess=(t3-t2)/1e6,total=(t3-t0)/1e6),near,far)
