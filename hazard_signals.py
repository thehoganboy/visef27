"""Unverified ROI signs, not a validated overhead/stair detector."""
import math
import numpy as np
import config


def special_candidates(raw,metric):
    from depth_engine import SingleObstacle
    h,w=raw.shape; top=max(1,int(h*config.TOP_MASK_RATIO)); bot=int(h*(1-config.BOTTOM_MASK_RATIO))
    out=[]
    if raw.size!=h*w or not np.isfinite(raw).all() or np.any(raw<=0): return out
    fg=metric(float(np.percentile(raw[:top],85))); bg=metric(float(np.percentile(raw[:top],30)))
    if fg<bg-config.OVERHEAD_DEPTH_DELTA_CM and fg<config.DIST_WARNING_CM:
        out.append(SingleObstacle(-2,w//2,top//2,(w//4,0,w//2,top),0,.6,fg,'OVERHEAD_HAZARD',math.nan,False))
    a=raw[max(0,bot-max(1,int(.05*h))):bot]; b=raw[bot:]
    if a.size and b.size:
        above=float(np.median(a)); below=float(np.median(b))
        if abs(above-below)/max(above,1)>config.DROP_OFF_GRADIENT_THRESH and below<above*.6:
            out.append(SingleObstacle(-1,w//2,(bot+h)//2,(w//4,bot,w//2,h-bot),0,.6,math.nan,'DROP_OFF_HAZARD',math.nan,False,measurement_basis='NONMETRIC_CUE'))
    return out
