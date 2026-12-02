"""Submersion proxy for rendered silhouette runs (render_eval_manifest.py output).

For each case: how distinct from the surrounding water is the lower part of the body
(feet end) compared with the upper part (head end)?

    visibility(region) = mean CIELAB distance of its pixels to the median colour of
                         the water around the swimmer
    ratio              = visibility(lower 35% of the body) / visibility(upper 35%)

A swimmer lying on top of the water has ratio near 1; one whose legs are under
translucent water has a clearly lower ratio.  The body axis comes from run.json
(``body``); runs rendered before it was recorded are skipped.  This is a proxy to
rank settings, not a realism score.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np


def visibility(lab: np.ndarray, region: np.ndarray, water: np.ndarray) -> float:
    if not region.any():
        return float("nan")
    return float(np.linalg.norm(lab[region] - water, axis=1).mean())


def case_ratio(run: Path, case: dict):
    body = case.get("body")
    if not body:
        return None
    stem = f"case_{case['case']:02d}"
    image = cv2.imread(str(run / "native_inpaint_outputs" / f"{stem}.jpg"))
    tight = cv2.imread(str(run / "tight_masks" / f"{stem}.png"), cv2.IMREAD_GRAYSCALE)
    if image is None or tight is None:
        return None
    size = image.shape[0]
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    mean, axis = body["mean"], body["axis"]
    along = (xx - mean[0]) * axis[0] + (yy - mean[1]) * axis[1]
    length = body["s1"] - body["s0"]
    inside = tight > 0
    grow = max(3, round(0.35 * length))
    zone = cv2.dilate(tight, cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (2 * grow + 1, 2 * grow + 1))) > 0
    ring = zone & ~(cv2.dilate(tight, cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (2 * round(0.12 * length) + 1,) * 2)) > 0)
    water = np.median(lab[ring], axis=0) if ring.any() else np.median(lab.reshape(-1, 3), axis=0)
    upper = inside & (along < body["s0"] + 0.35 * length)
    lower = inside & (along > body["s0"] + 0.65 * length)
    vis_upper, vis_lower = visibility(lab, upper, water), visibility(lab, lower, water)
    return {"case": case["case"], "upper": round(vis_upper, 2), "lower": round(vis_lower, 2),
            "ratio": round(vis_lower / vis_upper, 3) if vis_upper else None,
            "axis_method": body["method"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    summary = {}
    for run in args.runs:
        spec = json.loads((run / "run.json").read_text())
        rows = [r for r in (case_ratio(run, c) for c in spec["cases"]) if r]
        ratios = np.array([r["ratio"] for r in rows if r["ratio"] is not None])
        summary[run.name] = {
            "cases_scored": len(rows),
            "ratio_median": round(float(np.median(ratios)), 3) if len(ratios) else None,
            "ratio_mean": round(float(np.mean(ratios)), 3) if len(ratios) else None,
            "share_clearly_submerged_ratio_lt_0.75": round(float((ratios < 0.75).mean()), 2)
            if len(ratios) else None,
            "pose_axis_cases": sum(r["axis_method"] == "pose_keypoints" for r in rows),
            "per_case": rows}
        print(run.name, {k: v for k, v in summary[run.name].items() if k != "per_case"}, flush=True)
    args.output.write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
