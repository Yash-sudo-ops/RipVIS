"""Objective checks on rendered evaluation runs (render_eval_manifest.py output).

Per run: how many people YOLO11-seg finds in each generated 1024 px window
(the goal is exactly one), and for silhouette runs how well the detected person
overlaps the label bbox derived from the inpaint silhouette.

This is a screen, not a realism score: a detector can miss a submerged swimmer
or accept a distorted one.  The contact sheets still need to be looked at.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
from ultralytics import YOLO

CONF = 0.25


def iou(a, b) -> float:
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, x1 - x0) * max(0, y1 - y0)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union else 0.0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--weights", type=Path, default=Path("models/yolo11m-seg.pt"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    model = YOLO(str(args.weights))
    summary = {}
    for run in args.runs:
        spec = json.loads((run / "run.json").read_text())
        counts, overlaps = [], []
        for case in spec["cases"]:
            stem = f"case_{case['case']:02d}"
            image = cv2.imread(str(run / "native_inpaint_outputs" / f"{stem}.jpg"))
            result = model.predict(image, imgsz=1024, conf=CONF, classes=[0],
                                   device="cpu", verbose=False)[0]
            boxes = result.boxes.xyxy.cpu().numpy() if len(result.boxes) else np.zeros((0, 4))
            counts.append(len(boxes))
            label = case.get("label_bbox_xyxy")
            if label is not None and len(boxes):
                x0, y0, side = case["window"]
                scale = image.shape[0] / side
                target = [(label[0] - x0) * scale, (label[1] - y0) * scale,
                          (label[2] - x0) * scale, (label[3] - y0) * scale]
                union = [boxes[:, 0].min(), boxes[:, 1].min(), boxes[:, 2].max(), boxes[:, 3].max()]
                overlaps.append(iou(union, target))
        counts = np.array(counts)
        summary[run.name] = {
            "cases": len(counts), "exactly_one_person": int((counts == 1).sum()),
            "zero_detected": int((counts == 0).sum()), "two_or_more": int((counts >= 2).sum()),
            "per_case_counts": counts.tolist(),
            "label_bbox_iou_mean": round(float(np.mean(overlaps)), 3) if overlaps else None,
            "label_bbox_iou_ge_0.5": int(sum(o >= .5 for o in overlaps)) if overlaps else None,
        }
        print(run.name, {k: v for k, v in summary[run.name].items() if k != "per_case_counts"}, flush=True)
    args.output.write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
