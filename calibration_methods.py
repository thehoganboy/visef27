"""Portable calibration artifacts in centimeters with bounded raw support."""
import numpy as np
from scipy.interpolate import PchipInterpolator
from scipy.optimize import least_squares
import config


def predict(artifact, raw):
    raw = np.asarray(raw, dtype=np.float64)
    low, high = artifact["raw_support"]
    valid = np.isfinite(raw) & (raw > 0)
    clipped = np.clip(raw, low, high)
    if artifact["method"] == "M1":
        a, b = artifact["parameters"]
        result = 100 / (a * clipped + b)
    else:
        knots = np.asarray(artifact["parameters"])
        result = PchipInterpolator(knots[:, 0], knots[:, 1], extrapolate=False)(clipped)
    result = np.where(valid, result, np.nan)
    return result, valid & (raw > high), valid & (raw < low)


def legacy():
    knots = sorted(config.CALIBRATION_NODES)
    return dict(method="M0", parameters=knots, raw_support=[knots[0][0], knots[-1][0]])


def decreasing(values, weights):
    blocks = []
    for index, (value, weight) in enumerate(zip(values, weights)):
        blocks.append([index,index,float(value)*weight,float(weight)])
        while len(blocks) > 1 and blocks[-2][2]/blocks[-2][3] < blocks[-1][2]/blocks[-1][3]:
            right = blocks.pop()
            left = blocks.pop()
            blocks.append([left[0],right[1],left[2]+right[2],left[3]+right[3]])
    result = np.empty(len(values))
    for start, end, total, weight in blocks:
        result[start:end+1] = total/weight
    return result


def fit(raw, cm, method, knots=16):
    valid = np.isfinite(raw) & (raw > 0) & np.isfinite(cm) & (cm > 0)
    raw, cm = np.asarray(raw)[valid], np.asarray(cm)[valid]
    if len(raw) < max(20, knots*2):
        raise ValueError("Insufficient calibration observations")
    low, high = np.quantile(raw,[.01,.99])
    if high <= low:
        raise ValueError("Degenerate raw disparity domain")
    keep = (raw >= low) & (raw <= high)
    r, z = raw[keep], cm[keep]/100
    if method == "M1":
        # Parameterize the denominator at the lower support endpoint.
        # Both slope and endpoint remain positive under robust inverse-depth fitting.
        result = least_squares(lambda p: p[0]*(r-low)+p[1]-1/z,
            [1e-4, max(1e-6, float(np.median(1/z)))],
            bounds=([1e-12,1e-8],[np.inf,np.inf]), loss="soft_l1", f_scale=.1)
        if not result.success:
            raise ValueError(result.message)
        a, c = result.x
        return dict(method="M1",parameters=[float(a),float(c-a*low)],raw_support=[float(low),float(high)])
    order = np.argsort(r,kind="stable")
    groups = np.array_split(order,knots)
    x = np.array([np.median(r[g]) for g in groups])
    y = decreasing([np.median(z[g])*100 for g in groups], [len(g) for g in groups])
    unique = np.r_[True,np.diff(x)>0]
    x, y = x[unique], y[unique]
    if len(x) < 2:
        raise ValueError("Insufficient distinct knots")
    return dict(method="M2",parameters=np.column_stack((x,y)).tolist(),raw_support=[float(x[0]),float(x[-1])])
