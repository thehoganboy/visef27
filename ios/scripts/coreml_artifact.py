"""Inventory and stage a Core ML artifact against a repository-reviewed metadata pin."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def inventory(root):
    if not root.is_dir() or root.is_symlink():
        raise ValueError('Expected a regular artifact directory')
    files = {}
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError('Symlinks are forbidden in Core ML artifacts')
        if path.is_file():
            files[path.relative_to(root).as_posix()] = sha256(path)
        elif not path.is_dir():
            raise ValueError('Unexpected artifact member')
    if not files:
        raise ValueError('Empty model artifact')
    return files


def validate(artifact, metadata_path, manifest):
    kind = artifact.suffix.removeprefix('.')
    metadata = json.loads(metadata_path.read_text())
    if kind not in ('mlpackage', 'mlmodelc') or metadata.get('artifact_kind') != kind:
        raise ValueError('Metadata must describe the exact artifact kind')
    if inventory(artifact) != metadata.get('files'):
        raise ValueError('Missing, extra or corrupted artifact files')
    if manifest['ios_approved_metadata_sha256'].get(kind) != sha256(metadata_path):
        raise ValueError('Metadata digest has no checked-in approval')
    spec = manifest['models'][metadata['model_id']]
    if (metadata['source_onnx_sha256'] != spec['sha256']
            or metadata['input_shape'] != spec['input_shape']
            or metadata['preprocessing'] != spec['preprocessing']
            or metadata['calibration_version'] != manifest['calibration_version']
            or metadata.get('calibration_compatibility') != 'VERIFIED'
            or metadata.get('parity_status') != 'VERIFIED'
            or not metadata.get('parity_evidence')):
        raise ValueError('Model identity, calibration or parity evidence mismatch')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--approved-dir', type=Path, required=True)
    parser.add_argument('--app', type=Path, required=True)
    args = parser.parse_args()
    manifest_path = Path(__file__).resolve().parents[2] / 'models/manifest.json'
    manifest = json.loads(manifest_path.read_text())
    artifacts = sorted(args.approved_dir.glob('DepthModel.ml*'))
    metadata = args.approved_dir/'DepthModel.metadata.json'
    if any(args.app.glob('DepthModel.*')):
        raise ValueError('Build already contains depth assets; stage only into a clean app')
    if not artifacts and not metadata.exists():
        print('DEGRADED: test-only IPA. No approved depth artifact bundled.')
        return
    if len(artifacts) != 1 or not metadata.is_file():
        raise ValueError('Supply exactly one approved artifact and its matching metadata')
    validate(artifacts[0], metadata, manifest)
    shutil.copytree(artifacts[0], args.app/artifacts[0].name)
    shutil.copyfile(metadata, args.app/metadata.name)
    shutil.copyfile(manifest_path, args.app/'DepthModel.manifest.json')
    validate(args.app/artifacts[0].name, args.app/metadata.name, manifest)
    print('Approved depth artifact staged and verified.')


if __name__ == '__main__':
    main()
