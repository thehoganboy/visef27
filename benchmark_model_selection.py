"""Known-data comparative screening; never fits or aligns predictions to GT."""
import argparse
import hashlib
import json
from pathlib import Path
import time
import cv2
import numpy as np
import config
from research_depth_models import ResearchAdapter
from model_integrity import sha256
from calibration_evaluation import Errors
from depth_baseline import distance_bins


def verify_runtime_thresholds():
    actual=[config.DIST_CRITICAL_CM,config.DIST_DANGER_CM,config.DIST_WARNING_CM,config.DIST_ALERT_CM,config.DIST_SAFE_CM]
    if actual != [40,80,140,200,250]:
        raise ValueError('Runtime thresholds differ from frozen research protocol; define a new protocol')


def choose(rows, limit, grouped):
    if not limit: return rows
    if grouped:
        first={}
        for r in rows: first.setdefault(r['group'],r)
        return sorted(first.values(),key=lambda r:hashlib.sha256(('5005:'+r['group']).encode()).hexdigest())[:limit]
    return [rows[i] for i in np.linspace(0,len(rows)-1,min(limit,len(rows)),dtype=int)]


def evaluate(rows, models, cache, common_cm=(13,350)):
    verify_runtime_thresholds()
    accum={name:{domain:dict(overall=Errors(),zones=[Errors() for _ in range(6)],scenes={})
                 for domain in ('full','common_gt_range')} for name in models}
    times={name:[] for name in models}
    cache_hits={name:0 for name in models}
    shared_count=0
    for index,row in enumerate(rows):
        image=cv2.imread(row['rgb'])
        depth_path=Path(row['depth'])
        gt=(np.load(depth_path,allow_pickle=False) if depth_path.suffix=='.npy' else cv2.imread(str(depth_path),-1))
        if image is None or gt is None or gt.ndim!=2 or gt.dtype==np.uint8 or gt.shape!=image.shape[:2]:
            raise ValueError('Invalid registered RGB-D pair')
        if sha256(Path(row['rgb']))!=row['rgb_sha256'] or sha256(depth_path)!=row['depth_sha256']:
            raise ValueError('Dataset content changed')
        gt=gt.astype(np.float64)*dict(cm=1,m=100,tum5000=.02)[row['unit']]
        predictions={}
        for name,model in models.items():
            key=hashlib.sha256((row['rgb_sha256']+model.identity).encode()).hexdigest()
            file=cache/(key+'.npz'); checksum=cache/(key+'.sha256')
            if file.exists() and checksum.exists():
                if sha256(file)!=checksum.read_text(): raise ValueError('Corrupt prediction cache')
                with np.load(file,allow_pickle=False) as data:
                    predictions[name]=tuple(data[k].copy() for k in ('depth_cm','near','far'))
                cache_hits[name]+=1
            else:
                result=model.infer(image)
                predictions[name]=(result.depth_cm,result.clipped_near,result.clipped_far)
                times[name].append(result.latency_ms)
                np.savez(file,depth_cm=result.depth_cm,near=result.clipped_near,far=result.clipped_far)
                checksum.write_text(sha256(file))
        # Report per-model validity on all eligible GT, and paired accuracy on the intersection.
        shared=np.isfinite(gt)&(gt>0)
        for pred,_,_ in predictions.values(): shared &= np.isfinite(pred)&(pred>0)
        shared_count+=int(shared.sum())
        for name,(pred,near,far) in predictions.items():
            for domain,values in accum[name].items():
                mask=np.ones(gt.shape,bool) if domain=='full' else (gt>=common_cm[0])&(gt<=common_cm[1])
                # Accuracy uses the same valid intersection; own validity is reported separately below.
                own=values.setdefault('own_validity',Errors())
                own.add(gt[mask],pred[mask],near[mask],far[mask])
                values.setdefault('own_scenes',{}).setdefault(row['group'],Errors()).add(gt[mask],pred[mask],near[mask],far[mask])
                mask &= shared
                values['overall'].add(gt[mask],pred[mask],near[mask],far[mask])
                values['scenes'].setdefault(row['group'],Errors()).add(gt[mask],pred[mask],near[mask],far[mask])
                for acc,zone in zip(values['zones'],distance_bins(gt,[40,80,140,200,250])):
                    selected=mask&zone
                    acc.add(gt[selected],pred[selected],near[selected],far[selected])
        print(f'frame {index+1}/{len(rows)}',flush=True)
    output={}
    for name,domains in accum.items():
        output[name]={}
        for domain,values in domains.items():
            scene={k:v.report() for k,v in values['scenes'].items()}
            scalar=('mae_cm','rmse_cm','abs_rel','delta1','signed_bias_cm','valid_rate','outside_knot_rate','near_as_far_rate','farther_zone_rate')
            balanced={}
            for metric in scalar:
                present=[v[metric] for v in scene.values() if v[metric] is not None]
                balanced[metric]=float(np.mean(present)) if present else None
            for metric in ('p95_absolute_error','positive_error_p95'):
                present=[v[metric] for v in scene.values() if v[metric] is not None]
                balanced[metric]={bound:float(np.mean([v[bound] for v in present])) if present and all(v[bound] is not None for v in present) else None for bound in ('lower_cm','upper_cm')}
            own_scene={k:v.report() for k,v in values['own_scenes'].items()}
            rates=[v['valid_rate'] for v in own_scene.values() if v['valid_rate'] is not None]
            balanced['own_valid_rate']=float(np.mean(rates)) if rates else None
            output[name][domain]=dict(paired_pixel_weighted=values['overall'].report(),own_validity=values['own_validity'].report(),
                scene_balanced=balanced,scenes=scene,own_scene_validity=own_scene,zones=[v.report() for v in values['zones']])
        output[name]['latency_uncached_ms']={stage:dict(p50=float(np.percentile([v[stage] for v in times[name]],50)),p95=float(np.percentile([v[stage] for v in times[name]],95))) for stage in times[name][0]} if times[name] else None
        output[name]['cache_hits']=cache_hits[name]
    return dict(models=output,images=len(rows),scenes=len({r['group'] for r in rows}),paired_valid_pixels=shared_count,common_gt_range_cm=common_cm)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--checkpoint',type=Path,required=True)
    p.add_argument('--source',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--cache',type=Path,required=True)
    p.add_argument('--limit',type=int,default=32)
    p.add_argument('--synthetic-index',type=Path)
    a=p.parse_args()
    a.output.mkdir(parents=True,exist_ok=False); a.cache.mkdir(parents=True,exist_ok=True)
    if a.synthetic_index:
        rows=json.loads(a.synthetic_index.read_text())
        domains={'SYNTHETIC_ALL':rows}
        domains.update({'SYNTHETIC_'+part.upper():[r for r in rows if r['partition']==part]
                        for part in ('calibration','validation','test')})
    else:
        directory=Path('reports/HE-004')
        nyu=json.loads((directory/'dataset-split.json').read_text())['test']
        tum=json.loads((directory/'tum-dataset.json').read_text())
        domains={'NYU_KNOWN':choose(nyu,a.limit,True),'TUM_KNOWN':choose(tum,a.limit,False)}
    protocol=dict(seed=5005,comparison='paired intersection of valid GT and predictions; per-model validity retained',
        selection='NYU one image per SHA256-ranked scene; TUM uniform chronological indices',
        purpose='known comparative screening, NOT unseen final test; NO fitting or GT alignment',limit=a.limit,
        common_gt_range_cm=[13,350],source_manifest_sha256=sha256(Path('models/research-manifest.json')))
    (a.output/'protocol.json').write_text(json.dumps(protocol,indent=2))
    (a.output/'image-list.json').write_text(json.dumps(domains,indent=2))
    models={name:ResearchAdapter(name,a.checkpoint,a.source) for name in ('B0','C1')}
    result=dict(status='COMPLETED',data_kind='SYNTHETIC' if a.synthetic_index else 'REAL_KNOWN_BENCHMARK',domains={})
    for name,rows in domains.items(): result['domains'][name]=evaluate(rows,models,a.cache)
    (a.output/'results.json').write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')


if __name__=='__main__': main()
