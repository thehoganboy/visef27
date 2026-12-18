"""HE-003 offline export of a verified traced model; never downloads or initializes random weights."""
import argparse
import subprocess
from coreml_artifact import inventory
import json
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--torchscript', type=Path, required=True)
    p.add_argument('--expected-sha256', required=True)
    p.add_argument('--model-id', required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--compile-dir', type=Path, help='Optional macOS output directory for a separate .mlmodelc candidate')
    a = p.parse_args()
    if a.output.suffix != '.mlpackage':
        p.error('--output must end in .mlpackage')
    from sys import path
    path.insert(0, str(Path(__file__).resolve().parents[2]))
    from model_integrity import MANIFEST, verify, sha256
    _, spec = verify(a.model_id)
    if sha256(a.torchscript) != a.expected_sha256:
        raise ValueError('TorchScript checksum mismatch')
    import torch
    import coremltools as ct
    import cv2
    import numpy as np
    from model_integrity import ResearchDepthModel, ROOT
    model = torch.jit.load(str(a.torchscript), map_location='cpu').eval()
    image = cv2.imread(str(ROOT/'tests/fixtures/he003/astronaut.png'))
    reference = ResearchDepthModel(a.model_id).infer(image)
    _, _, height, width = spec['input_shape']
    rgb = cv2.resize(cv2.cvtColor(image,cv2.COLOR_BGR2RGB),(width,height)).astype(np.float32)/255
    tensor = ((rgb-np.array(spec['preprocessing']['mean'],np.float32))/
              np.array(spec['preprocessing']['std'],np.float32)).transpose(2,0,1)[None]
    with torch.inference_mode():
        actual = model(torch.from_numpy(tensor)).squeeze().numpy()
    actual = cv2.resize(actual,(image.shape[1],image.shape[0]))
    if not np.isfinite(actual).all() or np.max(abs(actual-reference))/max(1e-6,float(np.max(abs(reference)))) > 1e-3:
        raise ValueError('TorchScript differs from manifest ONNX on fixed real input')
    # The traced source must accept normalized NCHW, as the ONNX reference does.
    class Normalize(torch.nn.Module):
        def __init__(self, source):
            super().__init__()
            self.source = source
            self.register_buffer('mean', torch.tensor(spec['preprocessing']['mean']).view(1,3,1,1))
            self.register_buffer('std', torch.tensor(spec['preprocessing']['std']).view(1,3,1,1))
        def forward(self, image):
            return self.source((image-self.mean)/self.std)
    traced = torch.jit.trace(Normalize(model).eval(), torch.zeros(spec['input_shape']))
    converted = ct.convert(traced, inputs=[ct.ImageType(name='x',shape=tuple(spec['input_shape']),
                           scale=1/255.,color_layout=ct.colorlayout.RGB)],
                           minimum_deployment_target=ct.target.iOS16,
                           compute_precision=ct.precision.FLOAT32)
    converted.save(str(a.output))
    metadata = dict(model_id=a.model_id, source_onnx_sha256=spec['sha256'],
                    torchscript_sha256=a.expected_sha256, input_shape=spec['input_shape'],
                    preprocessing=spec['preprocessing'],
                    calibration_version=json.loads(MANIFEST.read_text())['calibration_version'],
                    calibration_compatibility='UNVERIFIED',
                    torchscript_onnx_fixture_parity='VERIFIED_1e-3_MAX_RELATIVE',
                    parity_status='NOT_RUN', parity_evidence=None)
    def write_metadata(artifact):
        payload = dict(metadata, artifact_kind=artifact.suffix[1:], files=inventory(artifact))
        path = artifact.with_name(artifact.stem+'.metadata.json')
        path.write_text(json.dumps(payload, indent=2)+'\n')

    if a.compile_dir and a.compile_dir.resolve() == a.output.parent.resolve():
        raise ValueError('Use separate directories for package and compiled metadata')
    write_metadata(a.output)
    if a.compile_dir:
        a.compile_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(['xcrun','coremlcompiler','compile',str(a.output),str(a.compile_dir)],check=True)
        write_metadata(a.compile_dir/a.output.with_suffix('.mlmodelc').name)
    print('Exported research candidate; native parity and calibration review required.')

if __name__ == '__main__':
    main()
