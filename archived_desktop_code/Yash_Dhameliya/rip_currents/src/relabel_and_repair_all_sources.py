"""Make a non-destructive, conservative revision of all-source training pairs.

The contact-sheet review is recorded in dataset_audits/all_sources_relabel_20261111.
Only clear appearances/actions are named. Detector boxes are used to repair
edit regions, never to assert that hidden anatomy or a swimming stroke exists.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import cv2
import numpy as np


def sea_description(index: int) -> tuple[str, str]:
    """Conservative descriptions for visually reviewed contiguous video scenes."""
    if index in {0, 1} or 14 <= index <= 17 or index in {74, 75}:
        return "boat", "Aerial photograph of a boat on water."
    if 659 <= index <= 661 or 664 <= index <= 667 or 670 <= index <= 673:
        return "surface_float", "Overhead photograph of a person floating in water, wearing a bright life jacket; arms and legs are visible."
    if 662 <= index <= 663 or 668 <= index <= 669 or 674 <= index <= 681 or 684 <= index <= 685 or 692 <= index <= 693 or 696 <= index <= 697 or 722 <= index <= 723 or 728 <= index <= 729 or 732 <= index <= 735 or 738 <= index <= 747 or 750 <= index <= 757:
        return "streamline_glide", "Overhead photograph of a horizontal swimmer in water, with both arms extended ahead and legs trailing behind."
    if 682 <= index <= 683 or 686 <= index <= 691 or 694 <= index <= 695 or 698 <= index <= 721 or 724 <= index <= 727 or 730 <= index <= 731 or 736 <= index <= 737:
        return "surface_float", "Overhead photograph of a person floating in water wearing a bright life jacket, with arms and legs spread apart."
    if 758 <= index <= 763:
        return "surface_float", "Overhead photograph of a person floating in water with arms spread apart and green swim shorts."
    if 764 <= index <= 785:
        return "upright_water", "Overhead photograph of a person partly upright in brown water, with the head and arms above the surface."
    if 786 <= index <= 801:
        return "surface_float", "Overhead photograph of a person in brown water wearing a bright life jacket; arms and part of the legs are visible."
    if 802 <= index <= 887:
        return "upright_water", "Overhead photograph of a person in choppy water, wearing green sleeves and dark swimwear; the head and upper body are visible above the surface."
    if 888 <= index <= 909:
        return "prone_swim", "Overhead photograph of a prone person moving through brown water in dark swimwear, with arms at the surface."
    if 293 <= index <= 390:
        return "surface_float", "Overhead photograph of a person floating at the water surface in a bright life jacket."
    if 400 <= index <= 510:
        return "upright_water", "Overhead photograph of a person upright in water wearing a bright life jacket; the upper body is above the surface."
    if 550 <= index <= 640:
        return "prone_swim", "Overhead photograph of a person swimming at the water surface in a bright life jacket."
    return "pose_unverified", "Overhead photograph of a person at the water surface."


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    args.output.mkdir(parents=True)
    (args.output / "masks").mkdir()
    src = json.loads((args.source / "manifest_training_ready.json").read_text())
    evidence = {e["filename"]: e for e in json.loads((args.source / "detection_evidence.json").read_text())}
    captions = {}
    report = []
    for item in src["items"]:
        name = item["filename"]
        ev = evidence[name]
        row = dict(item)
        people = [(float(score), box) for label, score, box in ev["detections"]
                  if label == "person" and float(score) >= 0.25]
        people.sort(reverse=True, key=lambda x: x[0])
        if name.startswith("sea_"):
            index = int(name.split("_")[1].split(".")[0])
            pose, caption = sea_description(index)
        else:
            pose, caption = "pose_unverified", "Photograph of a person in or at the water."
        if ev["status"] == "boat_detected_no_verified_person" or pose == "boat":
            pose, caption = "boat", "Photograph of a boat on water."
        elif not people:
            pose, caption = "person_unverified", "Photograph of a water scene; no complete person is clearly visible."
        elif name.startswith("desktop_") and item.get("pose") == "surface_float":
            pose, caption = "surface_float", "Photograph of a person floating at the water surface."
        # Old front-crawl labels were often extended-arm glides or floats.
        # Do not retain a stroke label solely because it appeared in metadata.
        mask = cv2.imread(row["mask_path"], cv2.IMREAD_GRAYSCALE)
        if mask is None or mask.shape != (1024, 1024):
            raise ValueError(f"Missing/incorrect mask: {name}")
        coverage_before = None
        coverage_after = None
        repaired = False
        if people and pose != "boat":
            box = people[0][1]
            x0, y0, x1, y1 = [int(round(v)) for v in box]
            x0, y0 = max(0, x0), max(0, y0)
            x1, y1 = min(1023, x1), min(1023, y1)
            if x1 > x0 and y1 > y0:
                coverage_before = round(float((mask[y0:y1+1, x0:x1+1] > 127).mean()), 4)
                if coverage_before < 0.95:
                    # Recenter on the visible person. Unioning with the old
                    # misplaced mask can erase nearly the whole canvas.
                    bx0, by0, bx1, by1 = x0, y0, x1, y1
                    pad_x = max(24, int((x1 - x0) * 0.20))
                    pad_y = max(24, int((y1 - y0) * 0.20))
                    bx0, by0 = max(0, bx0 - pad_x), max(0, by0 - pad_y)
                    bx1, by1 = min(1023, bx1 + pad_x), min(1023, by1 + pad_y)
                    # A broad rectangle is an edit region, not a human silhouette.
                    fixed = np.zeros_like(mask)
                    cv2.rectangle(fixed, (bx0, by0), (bx1, by1), 255, -1)
                    if np.all(fixed > 127):
                        # Very close subjects may touch every edge. Keep a
                        # narrow band of real water as inpainting context.
                        fixed[:16, :] = 0
                        fixed[-16:, :] = 0
                        fixed[:, :16] = 0
                        fixed[:, -16:] = 0
                    out_mask = args.output / "masks" / name
                    cv2.imwrite(str(out_mask), fixed)
                    row["mask_path"] = str(out_mask.resolve())
                    mask = fixed
                    repaired = True
                coverage_after = round(float((mask[y0:y1+1, x0:x1+1] > 127).mean()), 4)
        row["caption"] = caption
        row["pose"] = pose
        row["annotation_basis"] = "contact_sheet_review_conservative"
        row["mask_basis"] = "broad_bbox_and_water_repair" if repaired else item.get("mask_basis", "original")
        row["person_bbox_mask_coverage"] = coverage_after
        captions[name] = caption
        item.clear()
        item.update(row)
        report.append({"filename": name, "pose": pose, "caption": caption,
                       "mask_repaired": repaired, "coverage_before": coverage_before,
                       "coverage_after": coverage_after})
    def write(name: str, value: object) -> None:
        (args.output / name).write_text(json.dumps(value, indent=2) + "\n")
    write("manifest.json", src)
    write("captions.json", captions)
    write("decisions.json", json.loads((args.source / "decisions.json").read_text()))
    write("review_report.json", report)
    summary = {"pairs": len(report), "masks_repaired": sum(r["mask_repaired"] for r in report),
               "pose_counts": dict(Counter(r["pose"] for r in report)),
               "remaining_low_bbox_coverage": [r["filename"] for r in report
                                               if r["coverage_after"] is not None and r["coverage_after"] < 0.95],
               "contact_sheets": "dataset_audits/all_sources_relabel_20261111/contact_sheets"}
    write("summary.json", summary)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
