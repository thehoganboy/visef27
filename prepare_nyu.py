"""Convert the official NYU v2 labeled HDF5 .mat without inferring units or scenes."""
import argparse
import csv
from pathlib import Path
import cv2
import numpy as np


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mat', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    import h5py
    a.output.mkdir(parents=True, exist_ok=True)
    with h5py.File(a.mat, 'r') as data, (a.output/'pairs.csv').open('w', newline='') as out:
        writer = csv.writer(out)
        writer.writerow(['rgb','depth','unit','scene'])
        if data['images'].shape[1:] != (3,640,480) or data['depths'].shape[1:] != (640,480):
            raise ValueError('Unexpected official NYU HDF5 axis layout')
        for i in range(len(data['images'])):
            rgb = np.asarray(data['images'][i]).transpose(2,1,0)
            depth = np.asarray(data['depths'][i], dtype=np.float32).T
            scene = ''
            if 'scenes' in data:
                reference = data['scenes'][i,0] if data['scenes'].shape[0] > 1 else data['scenes'][0,i]
                scene = ''.join(chr(int(c)) for c in np.asarray(data[reference]).ravel())
            if not cv2.imwrite(str(a.output/f'{i:05d}.png'),cv2.cvtColor(rgb,cv2.COLOR_RGB2BGR)):
                raise OSError('Image export failed')
            np.save(a.output/f'{i:05d}.npy',depth,allow_pickle=False)
            writer.writerow([f'{i:05d}.png',f'{i:05d}.npy','m',scene])


if __name__ == '__main__': main()
