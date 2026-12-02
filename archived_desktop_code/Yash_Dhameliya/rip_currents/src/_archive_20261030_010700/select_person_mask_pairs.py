"""Select the reliable subset of build_person_mask_pairs.py output for training.

Writes manifest/decisions/captions files in the format train_real_inpaint_lora.py
reads, plus a contact sheet of exactly what was kept so the selection can be
inspected.  Nothing in the source folder is modified or deleted.

A photo is kept when its silhouette is trustworthy by construction:
  * a person-class mask with confidence >= PERSON_CONF, or
  * a non-person-class mask (submerged swimmers are often labelled bird/dog)
    with confidence >= NONPERSON_CONF,
and the silhouette fills a plausible share of its bounding box, and the wake
ring does not run off the crop (which would leave no real water context).
Extra ``--exclude`` filenames are dropped after a visual check.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

PERSON_CONF = 0.30
NONPERSON_CONF = 0.40
FILL_RANGE = (0.15, 0.95)


def keep(item: dict) -> str | None:
    """Return None to keep, otherwise the rejection reason."""
    if "mask_path" not in item:
        return "no_mask"
    conf, fill = item["segment_confidence"], item["silhouette_fill"]
    if item["segment_class"] == "person":
        if conf < PERSON_CONF:
            return "low_confidence"
    elif conf < NONPERSON_CONF:
        return "low_confidence_nonperson"
    if not FILL_RANGE[0] <= fill <= FILL_RANGE[1]:
        return "implausible_fill"
    if "ring_touches_crop_edge" in item["flags"]:
        return "ring_touches_crop_edge"
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--exclude", type=Path, default=None,
                        help="JSON list of filenames to drop after visual review")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    args.output.mkdir(parents=True)
    items = json.loads((args.source / "manifest.json").read_text())["items"]
    excluded = set(json.loads(args.exclude.read_text())) if args.exclude else set()
    kept, rejected = [], Counter()
    for item in items:
        reason = "manual_exclude" if item["filename"] in excluded else keep(item)
        if reason:
            rejected[reason] += 1
        else:
            kept.append(item)
    groups_in_val = {i["group"] for i in kept if i["split"] == "validation"}
    groups_in_train = {i["group"] for i in kept if i["split"] == "train"}
    if groups_in_val & groups_in_train:
        raise ValueError("a source group appears in both splits")
    decisions = {i["filename"]: True for i in kept}
    captions = {i["filename"]: i["caption"] for i in kept}
    (args.output / "manifest.json").write_text(json.dumps({"items": kept}, indent=2) + "\n")
    (args.output / "decisions.json").write_text(json.dumps(decisions, indent=2) + "\n")
    (args.output / "captions.json").write_text(json.dumps(captions, indent=2) + "\n")
    summary = {"kept": len(kept), "train": sum(i["split"] == "train" for i in kept),
               "validation": sum(i["split"] == "validation" for i in kept),
               "rejected": dict(rejected)}
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")

    tiles = []
    for item in kept:
        image = cv2.imread(item["path"])
        tight = cv2.imread(item["tight_mask_path"], cv2.IMREAD_GRAYSCALE)
        water = cv2.imread(item["mask_path"], cv2.IMREAD_GRAYSCALE)
        overlay = image.astype(np.float32)
        ring = (water > 0) & (tight == 0)
        overlay[ring] = .6 * overlay[ring] + .4 * np.array([230, 90, 30], np.float32)
        overlay[tight > 0] = .45 * overlay[tight > 0] + .55 * np.array([40, 40, 230], np.float32)
        scale = min(238 / image.shape[1], 178 / image.shape[0])
        overlay = cv2.resize(overlay.astype(np.uint8), None, fx=scale, fy=scale,
                             interpolation=cv2.INTER_AREA)
        tile = np.full((200, 240, 3), 235, np.uint8)
        tile[:overlay.shape[0], :overlay.shape[1]] = overlay
        cv2.putText(tile, item["filename"][6:-4] + " " + item["segment_class"][:5],
                    (3, 194), cv2.FONT_HERSHEY_SIMPLEX, .38, (30, 30, 30), 1, cv2.LINE_AA)
        tiles.append(tile)
    columns = 6
    for page, offset in enumerate(range(0, len(tiles), 42)):
        chunk = tiles[offset:offset + 42]
        chunk += [np.zeros_like(tiles[0])] * ((-len(chunk)) % columns)
        sheet = np.vstack([np.hstack(chunk[i:i + columns]) for i in range(0, len(chunk), columns)])
        cv2.imwrite(str(args.output / f"kept_{page:02d}.jpg"), sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
