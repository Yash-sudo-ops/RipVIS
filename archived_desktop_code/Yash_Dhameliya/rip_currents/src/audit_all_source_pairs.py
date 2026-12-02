"""Detector-assisted audit of all-source pairs before SDXL training.

Detection is evidence, not proof of anatomy or stroke. It only prevents known
non-person crops from being captioned as swimmers and checks mask placement.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
from ultralytics import YOLO


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--model", type=Path, default=Path("models/yolo11m-seg.pt"))
    parser.add_argument("--device", default="0")
    args = parser.parse_args()
    manifest = json.loads((args.dataset / "manifest.json").read_text())
    items = manifest["items"]
    model = YOLO(str(args.model))
    evidence = []
    for index, item in enumerate(items):
        result = model.predict(item["path"], imgsz=640, conf=0.12,
                               device=args.device, verbose=False)[0]
        boxes = result.boxes
        classes = boxes.cls.cpu().numpy().astype(int) if boxes is not None else []
        scores = boxes.conf.cpu().numpy() if boxes is not None else []
        coords = boxes.xyxy.cpu().numpy() if boxes is not None else []
        detected = [(model.names[cls], float(score), [float(v) for v in box])
                    for cls, score, box in zip(classes, scores, coords)]
        people = [row for row in detected if row[0] == "person"]
        boats = [row for row in detected if row[0] in {"boat", "surfboard"}]
        best = max(people, key=lambda row: row[1]) if people else None
        mask = cv2.imread(item["mask_path"], cv2.IMREAD_GRAYSCALE)
        if mask is None:
            raise FileNotFoundError(item["mask_path"])
        overlap = None
        if best:
            x0, y0, x1, y1 = [round(v) for v in best[2]]
            x0, y0 = max(0, x0), max(0, y0)
            x1, y1 = min(mask.shape[1], x1), min(mask.shape[0], y1)
            if x1 > x0 and y1 > y0:
                overlap = float(np.mean(mask[y0:y1, x0:x1] > 0))
        status = ("person_detected" if best and best[1] >= 0.25 else
                  "boat_detected_person_unverified" if boats and max(x[1] for x in boats) >= 0.25 else
                  "person_unverified")
        # Retain every source, but avoid a false person caption on negatives.
        if status != "person_detected":
            item["pose"] = "unlabeled"
            item["caption"] = ("Drone photograph of a boat on water."
                               if status == "boat_detected_person_unverified" else
                               "Photograph of a water scene.")
        elif overlap is not None and overlap < 0.5:
            # Keep the existing mask and record the issue for review. An
            # automatic tight person mask would change the training task.
            item["mask_review"] = "person_box_mostly_outside_mask"
        item["detection_status"] = status
        item["detected_person_confidence"] = round(best[1], 4) if best else None
        item["person_bbox_mask_coverage"] = round(overlap, 3) if overlap is not None else None
        evidence.append({"filename": item["filename"], "status": status,
                         "person_confidence": item["detected_person_confidence"],
                         "mask_coverage": item["person_bbox_mask_coverage"],
                         "detections": detected[:5]})
        if (index + 1) % 100 == 0:
            print(f"[audit] {index + 1}/{len(items)}", flush=True)
    (args.dataset / "manifest_audited.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (args.dataset / "detection_evidence.json").write_text(json.dumps(evidence, indent=2) + "\n")
    (args.dataset / "captions_audited.json").write_text(
        json.dumps({i["filename"]: i["caption"] for i in items}, indent=2) + "\n")
    summary = {"items": len(items), "status": dict(Counter(i["detection_status"] for i in items)),
               "poses": dict(Counter(i["pose"] for i in items)),
               "mask_coverage_warning": sum(i.get("mask_review") is not None for i in items)}
    (args.dataset / "audit_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(summary, flush=True)


if __name__ == "__main__":
    main()
