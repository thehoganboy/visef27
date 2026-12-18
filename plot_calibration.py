"""Export held-out research figures after model selection has been locked."""
import argparse
import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from calibrate_depth import Frames
from calibration_methods import predict


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--results",type=Path,required=True)
    p.add_argument("--cache",type=Path,required=True)
    args = p.parse_args()
    directory = args.results
    results = json.loads((directory/"results.json").read_text())
    if results["status"]!="COMPLETED" or not (directory/"selection-lock.json").exists():
        raise ValueError("Completed frozen held-out evaluation required")
    models = {name:json.loads((directory/(name+".json")).read_text()) for name in ("M0","M1","M2")}
    rows = json.loads((directory/"dataset-split.json").read_text())["test"]
    frames = Frames(args.cache)
    scatter = {name:[] for name in models}
    for row in rows:
        row["rgb"],row["depth"] = Path(row["rgb"]),Path(row["depth"])
        raw, gt = frames.read(row)
        positions = np.linspace(0,gt.size-1,32,dtype=int)
        for name, artifact in models.items():
            output = predict(artifact,raw)[0].ravel()[positions]
            scatter[name].append(np.column_stack((gt.ravel()[positions],output)))
        if len(scatter["M0"])*32 >= 10000:
            break
    fig, axes = plt.subplots(1,3,figsize=(12,4),layout="constrained")
    for axis,(name,points) in zip(axes,scatter.items()):
        points = np.concatenate(points)
        axis.scatter(points[:,0],points[:,1],s=2,alpha=.25)
        axis.plot([0,1000],[0,1000],color="black",linewidth=1)
        axis.set(title=name,xlabel="GT optical depth (cm)",ylabel="Predicted projection (cm)",xlim=(0,1000),ylim=(0,1000))
    fig.suptitle("Held-out deterministic display sample; full metrics in JSON")
    fig.savefig(directory/"predicted-vs-gt.png",dpi=160)
    plt.close(fig)
    fig,ax = plt.subplots(figsize=(8,4),layout="constrained")
    for name in models:
        zone = results["held_out"][name]["zones"]
        ax.plot(range(6),[z["mae_cm"] if z["mae_cm"] is not None else np.nan for z in zone],marker="o",label=name)
    ax.set_xticks(range(6),["0-40","40-80","80-140","140-200","200-250","250+"],rotation=15)
    ax.set(xlabel="GT optical-depth bin (cm)",ylabel="MAE (cm)")
    ax.legend()
    fig.savefig(directory/"error-by-distance.png",dpi=160)
    plt.close(fig)
    fig,ax = plt.subplots(figsize=(8,4),layout="constrained")
    for name in models:
        hist = np.asarray(results["held_out"][name]["plot_absolute_error_histogram"])
        ax.step(np.arange(1000),hist[:1000]/max(1,hist.sum()),label=name)
    ax.set(xlabel="Absolute error (cm, 1 cm bins)",ylabel="Fraction of valid held-out pixels",yscale="log")
    ax.legend()
    fig.savefig(directory/"error-distribution.png",dpi=160)
    plt.close(fig)


if __name__=="__main__":
    main()
