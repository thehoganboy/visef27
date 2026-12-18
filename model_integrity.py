"""Manifest-bound ONNX loading. Never substitutes a different model."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MANIFEST = ROOT / 'models/manifest.json'


class DepthConfigurationError(RuntimeError):
    """A fixed model configuration issue that needs intervention rather than retry."""


def calibration_trust(spec, calibration_version):
    return ('VERIFIED' if calibration_version and spec.get('calibration_compatibility') == 'VERIFIED'
            and spec.get('calibration_version') == calibration_version else 'UNVERIFIED')


def sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify(model_id, root=ROOT):
    import onnx
    root = Path(root).resolve()
    manifest = json.loads((root / 'models/manifest.json').read_text())
    spec = manifest['models'][model_id]
    path = (root / model_id).resolve()
    if not path.is_relative_to(root):
        raise ValueError('Model path escapes root')
    if sha256(path) != spec['sha256'] or path.stat().st_size != spec['bytes']:
        raise ValueError('Model checksum/size mismatch: ' + model_id)
    graph = onnx.load(str(path), load_external_data=False)
    declared = {str((root / item['path']).resolve()): item for item in spec['external_data']}
    def tensors(message):
        if isinstance(message, onnx.TensorProto):
            yield message
            return
        for field, value in message.ListFields():
            if field.type == field.TYPE_MESSAGE:
                for child in value if field.is_repeated else [value]:
                    yield from tensors(child)
    checked = set()
    for tensor in tensors(graph):
        fields = {x.key: x.value for x in tensor.external_data}
        if 'location' not in fields:
            continue
        data = (path.parent / fields['location']).resolve()
        if not data.is_relative_to(path.parent) or str(data) not in declared:
            raise ValueError('Undeclared/unsafe external data')
        if not data.exists():
            raise FileNotFoundError('Missing ONNX external data: ' + str(data))
        expected = declared[str(data)]['sha256']
        if str(data) not in checked and (not expected or sha256(data) != expected):
            raise ValueError('External data checksum unverified/mismatched')
        checked.add(str(data))
        offset, length = int(fields.get('offset', 0)), int(fields.get('length', 0))
        if min(offset,length) < 0 or offset + length > data.stat().st_size:
            raise ValueError('External tensor exceeds file bounds')
    if checked != set(declared):
        raise ValueError('External manifest and graph references differ')
    onnx.checker.check_model(str(path))
    return path, spec


class ResearchDepthModel:
    """Explicit research inference; raw output does not certify metric calibration."""
    def __init__(self, model_id, root=ROOT):
        import onnxruntime as ort
        self.path, self.spec = verify(model_id, root)
        self.model_id = model_id
        manifest = json.loads((Path(root) / 'models/manifest.json').read_text())
        self.calibration_status = calibration_trust(self.spec, manifest.get('calibration_version'))
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(str(self.path), options, providers=['CPUExecutionProvider'])
        actual = self.session.get_inputs()[0]
        if actual.name != self.spec['input_name'] or actual.shape != self.spec['input_shape'] or actual.type != 'tensor(float)':
            raise ValueError('Manifest input signature mismatch')

    def infer(self, bgr):
        import cv2
        import numpy as np
        _, _, height, width = self.spec['input_shape']
        preprocessing = self.spec['preprocessing']
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        image = cv2.resize(rgb, (width, height), interpolation=cv2.INTER_LINEAR).astype(np.float32)
        tensor = ((image * preprocessing['scale'] - np.array(preprocessing['mean'], np.float32)) /
                  np.array(preprocessing['std'], np.float32)).transpose(2, 0, 1)[None]
        output = self.session.run(None, {self.spec['input_name']: tensor})[0].squeeze()
        if output.ndim != 2:
            raise ValueError('Invalid raw model output')
        return cv2.resize(output, (bgr.shape[1], bgr.shape[0]), interpolation=cv2.INTER_LINEAR)
