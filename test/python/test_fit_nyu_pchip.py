"""Kiểm tra cận phân lớp và loại mốc không có số đo thực."""

import numpy as np

from scripts.fit_nyu_pchip import DISTANCES, evaluate, fit_knots, zones


def test_knots_keep_the_requested_distances_and_skip_missing_support():
    raw = np.array([140, 180, 230, 295, 375, 505, 560, 650], dtype=float)
    reference = np.array([350, 300, 250, 200, 150, 100, 70, 50], dtype=float)
    knots, observed = fit_knots([(raw, reference)] * 3, min_points=3, min_images=3)
    assert tuple(item["reference_cm"] for item in knots) == DISTANCES
    assert observed == [50, 350]
    assert [item["pchip_raw"] for item in knots if item["status"] == "fitted"] == raw.tolist()
    assert all(item["pchip_raw"] is None and item["status"] == "insufficient_support" for item in knots[-3:])


def test_held_out_validation_does_not_extrapolate():
    knots = [{"pchip_raw": 100.0, "reference_cm": 350.0}, {"pchip_raw": 400.0, "reference_cm": 50.0}]
    raw = np.array([100, 400, 500, np.nan])
    reference = np.array([350, 50, 29.9, 150])
    matrix, metrics = evaluate([(raw, reference)], knots, points=4, seed=2026)
    assert zones([29.9, 30, 69.9, 70, 149.9, 150]).tolist() == [0, 1, 1, 2, 2, 3]
    assert matrix.tolist() == [[0, 0, 0, 0, 1], [0, 1, 0, 0, 0], [0, 0, 0, 0, 0], [0, 0, 0, 1, 1]]
    assert metrics["valid_predictions"] == 2
    assert metrics["mae_cm"] == 0.0
