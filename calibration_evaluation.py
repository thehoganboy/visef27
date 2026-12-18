"""Streaming optical-axis depth errors with fixed 1 cm quantile histograms."""
import numpy as np
from depth_baseline import Metrics, distance_bins


class Errors(Metrics):
    def __init__(self):
        super().__init__()
        self.gt_min = float("inf")
        self.gt_max = 0.0
        self.signed = np.float64(0)
        self.absolute_hist = np.zeros(10001,np.int64)
        self.positive_hist = np.zeros(10001,np.int64)
        self.upzone = self.near_far = self.near_count = 0

    def add(self, gt, pred, near=None, far=None):
        super().add(gt,pred,near,far)
        valid = np.isfinite(gt) & (gt > 0) & np.isfinite(pred) & (pred > 0)
        g, p = gt[valid], pred[valid]
        if len(g):
            self.gt_min = min(self.gt_min,float(g.min()))
            self.gt_max = max(self.gt_max,float(g.max()))
        error = p-g
        self.signed += error.sum(dtype=np.float64)
        for histogram, values in ((self.absolute_hist,abs(error)),(self.positive_hist,np.maximum(0,error))):
            histogram += np.bincount(np.minimum(values.astype(np.int64),10000),minlength=10001)
        thresholds = [40,80,140,200,250]
        def zone(values):
            return np.select(distance_bins(values,thresholds), range(6),default=-1)
        self.upzone += int(np.count_nonzero(zone(p)>zone(g)))
        close = g <= 80
        self.near_count += int(close.sum())
        self.near_far += int(np.count_nonzero(close & (p >= 140)))

    def quantile(self, histogram, q):
        if not self.valid:
            return None
        index = int(np.searchsorted(histogram.cumsum(), int(np.ceil(self.valid*q))))
        return dict(lower_cm=index,upper_cm=index+1 if index<10000 else None)

    def report(self):
        return dict(super().report(),evaluated_gt_range_cm=[self.gt_min,self.gt_max] if self.valid else None,signed_bias_cm=float(self.signed/self.valid) if self.valid else None,
            median_absolute_error=self.quantile(self.absolute_hist,.5),
            p90_absolute_error=self.quantile(self.absolute_hist,.9),
            p95_absolute_error=self.quantile(self.absolute_hist,.95),
            positive_error_p95=self.quantile(self.positive_hist,.95),
            farther_zone_rate=self.upzone/self.valid if self.valid else None,
            near_as_far_rate=self.near_far/self.near_count if self.near_count else None,
            near_valid_count=self.near_count)
