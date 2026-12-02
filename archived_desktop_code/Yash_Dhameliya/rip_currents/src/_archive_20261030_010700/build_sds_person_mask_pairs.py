"""Person-shaped inpainting masks for the SeaDronesSee swimmer crops.

Same silhouette + wake-ring construction as build_person_mask_pairs.py, applied to
the real drone-view crops in dataset_sources/seadronessee_v2.  The crops are the
training targets; nothing is synthesized or edited in place.  Each crop also gets
a vivid-orange share (life-jacket proxy) so the training mix can be balanced on
clothing, and a truthful caption built from that measurement only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
from ultralytics import YOLO

from build_person_mask_pairs import (NONPERSON_MIN_CONF, ROOT, build_masks,
                                     person_silhouette, review_flags, tile_for)
from curate_real_swimmers import source_group

SOURCES = ("selective_highres_20261007", "single_swimmer_highres_20261007",
           "submerged_sequences_20261007")
ORANGE_JACKET_SHARE = 0.06


def orange_share(image: np.ndarray, mask: np.ndarray) -> float:
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    inside = mask > 0
    if not inside.any():
        return 0.0
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    vivid = (hue >= 3) & (hue <= 22) & (sat >= 150) & (val >= 140)
    return float((vivid & inside).sum() / inside.sum())


def caption(share: float) -> str:
    attire = " wearing an orange life jacket" if share >= ORANGE_JACKET_SHARE else ""
    return ("Drone photograph from above of one adult swimming in open water" + attire +
            ", body partly covered by the water surface and ripples.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source", type=Path,
                        default=ROOT / "dataset_sources/seadronessee_v2")
    parser.add_argument("--weights", type=Path, default=ROOT / "models/yolo11m-seg.pt")
    parser.add_argument("--device", default="0")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    seen, files = set(), []
    for folder in SOURCES:
        for path in sorted((args.source / folder / "crops").glob("*")):
            if path.suffix.lower() in {".jpg", ".jpeg", ".png"} and path.name not in seen:
                seen.add(path.name)
                files.append((folder, path))
    model = YOLO(str(args.weights))
    for part in ("images", "masks_tight", "masks_water", "previews"):
        (args.output / part).mkdir(parents=True)
    items, tiles = [], []
    for index, (folder, source) in enumerate(files):
        image = cv2.imread(str(source))
        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        result = model.predict(rgb, imgsz=640, conf=.05, classes=[0],
                               device=args.device, verbose=False)[0]
        silhouette, conf, n_persons, cls = person_silhouette(result, image.shape[:2])
        class_name = "person"
        if silhouette is None or not np.any(silhouette):
            result = model.predict(rgb, imgsz=640, conf=.05, classes=None,
                                   device=args.device, verbose=False)[0]
            silhouette, conf, n_persons, cls = person_silhouette(result, image.shape[:2])
            class_name = model.names.get(cls, "unknown") if cls >= 0 else "none"
            if silhouette is not None and conf < NONPERSON_MIN_CONF:
                silhouette = None
        stem = f"sdsmask_{index:03d}"
        item = {
            "filename": f"{stem}.png", "source_path": str(source), "source_folder": folder,
            "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "group": source_group(source.name), "role": "core_real_drone",
            "segment_confidence": round(conf, 3), "n_persons_detected": n_persons,
            "segment_class": class_name, "source_rights": "SeaDronesSee (research use)",
        }
        if silhouette is None or not np.any(silhouette):
            item.update(status="needs_review", flags=["no_person_segmented"])
            items.append(item)
            blank = np.full((240, 320, 3), 200, np.uint8)
            cv2.putText(blank, f"{stem} NO PERSON FOUND", (4, 120),
                        cv2.FONT_HERSHEY_SIMPLEX, .45, (0, 0, 160), 1, cv2.LINE_AA)
            tiles.append(blank)
            continue
        crop, tight, water, box = build_masks(image, silhouette)
        flags, fill = review_flags(conf, n_persons, tight, box, water)
        if class_name != "person":
            flags.append(f"non_person_class:{class_name}")
        share = orange_share(crop, tight)
        item_caption = caption(share)
        for part, data in (("images", crop), ("masks_tight", tight), ("masks_water", water)):
            cv2.imwrite(str(args.output / part / item["filename"]), data)
        item.update(
            status="needs_review" if flags else "auto_ok", flags=flags, caption=item_caption,
            path=str((args.output / "images" / item["filename"]).resolve()),
            mask_path=str((args.output / "masks_water" / item["filename"]).resolve()),
            tight_mask_path=str((args.output / "masks_tight" / item["filename"]).resolve()),
            width=crop.shape[1], height=crop.shape[0],
            person_width=box[2] - box[0], person_height=box[3] - box[1],
            silhouette_fill=round(fill, 3), long_side_px=max(box[2] - box[0], box[3] - box[1]),
            orange_share=round(share, 3))
        items.append(item)
        label = f"{stem} {item['group'][13:]} c={conf:.2f} o={share:.2f}" + (
            " " + ",".join(flags) if flags else "")
        tiles.append(tile_for(crop, tight, water, label[:58], bool(flags)))
        if (index + 1) % 50 == 0:
            print(f"[sds-masks] {index + 1}/{len(files)}", flush=True)
    for offset in range(0, len(tiles), 20):
        page = tiles[offset:offset + 20]
        page += [np.zeros_like(page[0])] * ((-len(page)) % 4)
        sheet = np.vstack([np.hstack(page[i:i + 4]) for i in range(0, len(page), 4)])
        cv2.imwrite(str(args.output / "previews" / f"masks_{offset // 20:02d}.jpg"), sheet,
                    [cv2.IMWRITE_JPEG_QUALITY, 90])
    (args.output / "manifest.json").write_text(json.dumps({"items": items}, indent=2) + "\n")
    usable = [i for i in items if "mask_path" in i]
    summary = {"crops": len(files), "usable": len(usable),
               "no_person": sum("no_person_segmented" in i["flags"] for i in items),
               "orange_jacket": sum(i.get("orange_share", 0) >= ORANGE_JACKET_SHARE for i in usable),
               "groups": len({i["group"] for i in usable}),
               "classes": dict(Counter(i["segment_class"] for i in usable))}
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
