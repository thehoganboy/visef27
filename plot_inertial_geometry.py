"""Render stored synthetic research evidence; does not run inference or select cases by error."""
import argparse
import json
from pathlib import Path
import cv2
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--root',type=Path,required=True)
    p.add_argument('--results',type=Path,required=True); p.add_argument('--output',type=Path,required=True); a=p.parse_args()
    result=json.loads(a.results.read_text())
    rows={(r['scenario'],r['frame']):r for r in result['rows'] if not r.get('fault_injection')}
    names=[('static-0.6',0),('static-1.2',0),('static-1.8',0),('rotation',1),('translation',1),('object-motion',1),
           ('overhead',0),('occluded',0),('slope',0),('stairs',0),('horizon',0)]
    figure,axes=plt.subplots(4,3,figsize=(11,11),layout='constrained')
    for ax in axes.flat: ax.axis('off')
    for ax,(scenario,frame) in zip(axes.flat,names):
        folder=a.root/(scenario+'-'+str(frame))
        packet=json.loads((folder/'capture.json').read_text())
        image=cv2.cvtColor(cv2.imread(str(folder/'rgb.png')),cv2.COLOR_BGR2RGB)
        row=rows[(scenario,frame)]; status=row['geometry']['status']
        ax.imshow(image)
        u,v=packet['ground_contacts'][0]['pixel']
        ax.plot(u,v,marker='x',color='cyan' if status=='VALID_RESEARCH' else 'orange',markersize=7)
        ax.set_title(scenario+'\n'+status,fontsize=10)
    figure.suptitle('SYNTHETIC: labeled reference pixels, not a validated ground detector or safety guidance')
    figure.savefig(a.output,dpi=130)


if __name__=='__main__': main()
