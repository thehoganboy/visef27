"""Frozen calibration/validation/test experiment on manifest-bound raw inference."""
import argparse
import hashlib
import json
from pathlib import Path
import time
import cv2
import numpy as np
from calibration_methods import fit, legacy, predict
from calibration_evaluation import Errors
from depth_baseline import load_pairs, distance_bins
from model_integrity import ResearchDepthModel, sha256, MANIFEST


MODEL = "android/app/src/main/assets/midas_small.onnx"
MODEL_SHA = "0f6727bda50b289a803b8146cdf531dae409927600f017778d07828ba6f1f82d"
THRESHOLDS = [40,80,140,200,250]
PROTOCOL = dict(version=1,seed=4004,split="60/20/remaining percent of SHA256-ordered scene IDs",
    fit_sample_limit=200000,fit_per_image=256,domain_quantiles=[.01,.99],
    m2_knots=[8,16,32],inverse_loss="soft_l1 inverse meters, f_scale=0.1",
    selection="unclipped eligible-pixel coverage within 0.02 of maximum, then scene-balanced near(<=80cm) positive error P95, near MAE, global MAE, candidate ID",
    evaluation="all eligible finite positive GT pixels; fixed 1 cm histograms; no per-test-image alignment")


def save(path, value):
    path.write_text(json.dumps(value,indent=2,allow_nan=False)+"\n")


def split(rows):
    groups = sorted({r["group"] for r in rows},key=lambda g:hashlib.sha256(("4004:"+g).encode()).hexdigest())
    if "" in groups or len(groups)<5:
        raise ValueError("At least five identified scene groups required for three-way split")
    a, b = max(1,int(.6*len(groups))),max(1,int(.2*len(groups)))
    partitions = [groups[:a],groups[a:a+b],groups[a+b:]]
    result = {name:[r for r in rows if r["group"] in members]
              for name,members in zip(("calibration","validation","test"),partitions)}
    for field in ("rgb_sha256","depth_sha256"):
        sets = [{r[field] for r in records} for records in result.values()]
        if any(sets[i]&sets[j] for i in range(3) for j in range(i)):
            raise ValueError("Cross-partition content leakage: "+field)
    return result


class Frames:
    def __init__(self, cache):
        self.model = ResearchDepthModel(MODEL)
        if self.model.spec["sha256"] != MODEL_SHA:
            raise ValueError("Experiment model identity differs")
        self.cache = cache
        cache.mkdir(parents=True,exist_ok=True)

    def read(self, row):
        image = cv2.imread(str(row["rgb"]))
        gt = np.load(row["depth"],allow_pickle=False) if row["depth"].suffix==".npy" else cv2.imread(str(row["depth"]),-1)
        if image is None or gt is None or gt.ndim!=2 or gt.dtype==np.uint8 or image.shape[:2]!=gt.shape:
            raise ValueError("Corrupt or unregistered RGB-D sample")
        gt = gt.astype(np.float64)*dict(mm=.1,cm=1,m=100,tum5000=.02)[row["unit"]]
        key = hashlib.sha256((row["rgb_sha256"]+MODEL_SHA+json.dumps(self.model.spec["preprocessing"],sort_keys=True)).encode()).hexdigest()
        array, checksum = self.cache/(key+".npy"),self.cache/(key+".sha256")
        if array.exists() and checksum.exists():
            if sha256(array)!=checksum.read_text():
                raise ValueError("Corrupt raw inference cache")
            raw = np.load(array,allow_pickle=False)
        else:
            raw = self.model.infer(image)
            np.save(array,raw,allow_pickle=False)
            checksum.write_text(sha256(array))
        if raw.shape!=gt.shape:
            raise ValueError("Cached shape differs from registered ground truth")
        return raw,gt


def evaluate(records, artifacts, frames):
    output = {}
    for name, artifact in artifacts.items():
        overall, zones, scenes, near_scenes, latency = Errors(),[Errors() for _ in range(6)],{},{},[]
        for row in records:
            raw, gt = frames.read(row)
            start = time.perf_counter_ns()
            pred, near, far = predict(artifact,raw)
            latency.append((time.perf_counter_ns()-start)/1e6)
            overall.add(gt,pred,near,far)
            scenes.setdefault(row["group"],Errors()).add(gt,pred,near,far)
            close = (gt > 0) & (gt <= 80)
            near_scenes.setdefault(row["group"],Errors()).add(gt[close],pred[close],near[close],far[close])
            for accumulator,mask in zip(zones,distance_bins(gt,THRESHOLDS)):
                accumulator.add(gt[mask],pred[mask],near[mask],far[mask])
        scene_reports = {key:value.report() for key,value in scenes.items()}
        balanced = {}
        for metric in ("mae_cm","rmse_cm","abs_rel","delta1","valid_rate","signed_bias_cm",
                       "outside_knot_rate","clipped_near_rate","clipped_far_rate","farther_zone_rate","near_as_far_rate"):
            values = [r[metric] for r in scene_reports.values() if r[metric] is not None]
            balanced[metric] = float(np.mean(values)) if values else None
        # Mean scene quantile bounds, not a pooled percentile. Each scene has equal weight.
        for metric in ("median_absolute_error","p90_absolute_error","p95_absolute_error","positive_error_p95"):
            values = [r[metric] for r in scene_reports.values() if r[metric] is not None]
            balanced[metric] = ({bound:float(np.mean([v[bound] for v in values]))
                                 if all(v[bound] is not None for v in values) else None
                                 for bound in ("lower_cm","upper_cm")} if values else None)
        output[name] = dict(pixel_weighted=overall.report(),zones=[z.report() for z in zones],
            scene_balanced_mean=balanced,scenes=scene_reports,
            near_scenes={key:value.report() for key,value in near_scenes.items()},
            plot_absolute_error_histogram=overall.absolute_hist.tolist(),
            mapping_latency_ms=dict(p50=float(np.percentile(latency,50)),p95=float(np.percentile(latency,95))))
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--index",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--cache",type=Path,required=True)
    parser.add_argument("--tum-root",type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=False)
    save(args.output/"protocol.json",PROTOCOL)
    report = dict(status="BLOCKED",data_kind="real RGB-D",manifest_sha256=sha256(MANIFEST))
    try:
        records = load_pairs(args.root,"nyu",args.index)
        partitions = split(records)
        serialized = {k:[{f:str(v) for f,v in r.items()} for r in rows] for k,rows in partitions.items()}
        save(args.output/"dataset-split.json",serialized)
        split_id = sha256(args.output/"dataset-split.json")
        frames = Frames(args.cache)
        rng = np.random.default_rng(4004)
        reservoir = np.empty((200000,2),np.float64)
        seen = 0
        distributions = {}
        for partition, rows in partitions.items():
            counts = np.zeros(6,np.int64)
            # Inspect GT coverage only. No model selection uses held-out GT.
            for row in rows:
                gt = np.load(row["depth"],allow_pickle=False) if row["depth"].suffix==".npy" else cv2.imread(str(row["depth"]),-1)
                gt = gt.astype(np.float64)*dict(mm=.1,cm=1,m=100,tum5000=.02)[row["unit"]]
                for i,mask in enumerate(distance_bins(gt,THRESHOLDS)):
                    counts[i] += np.count_nonzero(mask & np.isfinite(gt))
            distributions[partition] = dict(images=len(rows),scenes=len({r["group"] for r in rows}),pixels_by_zone=counts.tolist())
        for row in partitions["calibration"]:
            raw,gt = frames.read(row)
            valid = np.flatnonzero(np.isfinite(raw.ravel()) & (raw.ravel()>0) & np.isfinite(gt.ravel()) & (gt.ravel()>0))
            for index in valid[np.linspace(0,len(valid)-1,min(256,len(valid)),dtype=int)]:
                position = seen if seen<200000 else int(rng.integers(0,seen+1))
                if position<200000:
                    reservoir[position] = raw.ravel()[index],gt.ravel()[index]
                seen += 1
        samples = reservoir[:min(seen,200000)]
        artifacts = {"M0":legacy(),"M1":fit(samples[:,0],samples[:,1],"M1")}
        artifacts.update({f"M2-{k}":fit(samples[:,0],samples[:,1],"M2",k) for k in (8,16,32)})
        validation = evaluate(partitions["validation"],artifacts,frames)
        def coverage(value):
            metrics = value["pixel_weighted"]
            return (metrics["n"]-metrics["clipped"])/metrics["eligible"] if metrics["eligible"] else 0
        max_coverage = max(coverage(v) for v in validation.values())
        def rank(name):
            value = validation[name]
            close = [scene for scene in value["near_scenes"].values() if scene["n"]]
            near_mae = [z["mae_cm"] for z in close]
            p95 = [z["positive_error_p95"]["lower_cm"] for z in close]
            return (float(np.mean(p95)) if p95 else value["pixel_weighted"]["positive_error_p95"]["lower_cm"],
                    float(np.mean(near_mae)) if near_mae else value["scene_balanced_mean"]["mae_cm"],
                    value["scene_balanced_mean"]["mae_cm"],name)
        # Same validation ranking and coverage tolerance for the knot hyperparameter.
        m2_coverage = max(coverage(v) for n,v in validation.items() if n.startswith("M2"))
        m2 = min((n for n in artifacts if n.startswith("M2") and coverage(validation[n]) >= m2_coverage-.02),key=rank)
        finalists = {"M0":artifacts["M0"],"M1":artifacts["M1"],"M2":artifacts[m2]}
        selected = min((n for n in ("M0","M1",m2) if coverage(validation[n])>=max_coverage-.02),key=rank)
        save(args.output/"selection-lock.json",dict(selected=selected,m2_candidate=m2,validation=validation))
        # Only now run held-out model evaluation. All methods and selection are frozen.
        test = evaluate(partitions["test"],finalists,frames)
        for name, artifact in finalists.items():
            artifact.update(schema_version=1,model_sha256=MODEL_SHA,preprocessing=frames.model.spec["preprocessing"],
                calibration_status="UNVERIFIED",verified_metric_range_cm=None,dataset_split_sha256=split_id,
                calibration_observed_cm=[float(samples[:,1].min()),float(samples[:,1].max())],
                evaluated_test_gt_range_cm=test[name]["pixel_weighted"]["evaluated_gt_range_cm"],
                evidence_report="results.json",pretraining_overlap="UNKNOWN")
            save(args.output/(name+".json"),artifact)
        report.update(status="COMPLETED",distributions=distributions,selected_on_validation=selected,
                      m2_candidate=m2,held_out=test,calibration_samples=min(seen,200000),
                      recommendation="PM review and native parity required; near-range evidence must be assessed")
        paired = {}
        bootstrap_rng = np.random.default_rng(4004)
        for name in ("M1","M2"):
            ids = sorted(test["M0"]["scenes"])
            differences = np.array([test[name]["scenes"][g]["mae_cm"]-test["M0"]["scenes"][g]["mae_cm"]
                                    for g in ids if test[name]["scenes"][g]["n"] and test["M0"]["scenes"][g]["n"]])
            if len(differences)>=5:
                boot = np.array([bootstrap_rng.choice(differences,len(differences),replace=True).mean() for _ in range(2000)])
                paired[name] = dict(scene_count=len(differences),mean_mae_delta_cm=float(differences.mean()),
                                    percentile_95_interval_cm=np.percentile(boot,[2.5,97.5]).tolist())
            else:
                paired[name] = dict(status="INSUFFICIENT_SCENES")
        report["paired_scene_bootstrap_vs_M0"] = paired
        if args.tum_root:
            tum = load_pairs(args.tum_root,"tum")
            if {r["rgb_sha256"] for r in tum} & {r["rgb_sha256"] for r in records}:
                raise ValueError("Cross-dataset duplicate input")
            if {r["depth_sha256"] for r in tum} & {r["depth_sha256"] for r in records}:
                raise ValueError("Cross-dataset duplicate depth")
            save(args.output/"tum-dataset.json",[{k:str(v) for k,v in r.items()} for r in tum])
            report["tum_cross_dataset"] = evaluate(tum,finalists,frames)
        else:
            report["tum_cross_dataset"] = dict(status="NOT_RUN",reason="TUM root not supplied")
    except Exception as error:
        report["status"] = "BLOCKED"
        report["reason"] = type(error).__name__+": "+str(error)
    save(args.output/"results.json",report)
    if report["status"]!="COMPLETED":
        raise SystemExit(2)


if __name__=="__main__":
    main()
