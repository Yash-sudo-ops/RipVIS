"""Balanced training set of person-masked real photos (Desktop + SeaDronesSee).

Combines
  * Desktop photos from select_person_mask_pairs.py, keeping full-body figures and
    dropping head-and-shoulders portraits (blob-like silhouettes); and
  * SeaDronesSee drone crops from build_sds_person_mask_pairs.py, capped per
    sequence (consecutive frames are near-duplicates) and capped on the share of
    orange life-jacket subjects so the mix is not one outfit.

Splits keep whole source groups together.  Sampling weights come from ``role``
(core_real_drone vs desktop_real_photo) via train_real_inpaint_lora.py's
--core-sampling-fraction.  Nothing in the source folders is changed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np

from render_eval_manifest import elongation

SDS_PERSON_CONF, SDS_NONPERSON_CONF = 0.30, 0.40
FILL_RANGE = (0.15, 0.95)
ORANGE_JACKET_SHARE = 0.03   # measured over the tight mask; 0.06 under-counts vests
DESKTOP_MAX_FILL, DESKTOP_MIN_ELONGATION = 0.45, 1.7


def sds_ok(item: dict) -> bool:
    if "mask_path" not in item or "ring_touches_crop_edge" in item["flags"]:
        return False
    need = SDS_PERSON_CONF if item["segment_class"] == "person" else SDS_NONPERSON_CONF
    return (item["segment_confidence"] >= need
            and FILL_RANGE[0] <= item["silhouette_fill"] <= FILL_RANGE[1])


def has_black_padding(item: dict) -> bool:
    """Crops cut at the frame edge carry black fill blocks the model would learn."""
    image = cv2.imread(item["path"])
    return float((image.max(axis=2) < 8).mean()) > 0.01


def spread(items: list[dict], count: int) -> list[dict]:
    """``count`` items spread evenly through a name-sorted list."""
    items = sorted(items, key=lambda i: i["filename"])
    if len(items) <= count:
        return items
    return [items[int(round(k * (len(items) - 1) / (count - 1)))] for k in range(count)] \
        if count > 1 else items[:1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop", type=Path, required=True,
                        help="manifest.json from select_person_mask_pairs.py")
    parser.add_argument("--sds", type=Path, required=True,
                        help="manifest.json from build_sds_person_mask_pairs.py")
    parser.add_argument("--sds-exclude", type=Path, default=None)
    parser.add_argument("--desktop-exclude", type=Path, default=None,
                        help="JSON list of Desktop filenames (standing / bust shots) to drop")
    parser.add_argument("--sds-val-fraction", type=float, default=0.18)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--per-group", type=int, default=10)
    parser.add_argument("--max-orange-fraction", type=float, default=0.30)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    args.output.mkdir(parents=True)

    desktop_excluded = set(json.loads(args.desktop_exclude.read_text())) if args.desktop_exclude else set()
    desktop = [i for i in json.loads(args.desktop.read_text())["items"]
               if i["filename"] not in desktop_excluded
               and (i["silhouette_fill"] <= DESKTOP_MAX_FILL or elongation(i) >= DESKTOP_MIN_ELONGATION)]
    excluded = set(json.loads(args.sds_exclude.read_text())) if args.sds_exclude else set()
    sds_all = [i for i in json.loads(args.sds.read_text())["items"]
               if sds_ok(i) and i["filename"] not in excluded and not has_black_padding(i)]
    by_group = defaultdict(list)
    for item in sds_all:
        by_group[item["group"]].append(item)
    sds = [i for group in sorted(by_group) for i in spread(by_group[group], args.per_group)]
    orange = [i for i in sds if i["orange_share"] >= ORANGE_JACKET_SHARE]
    plain = [i for i in sds if i["orange_share"] < ORANGE_JACKET_SHARE]
    allowed = int(args.max_orange_fraction / (1 - args.max_orange_fraction) * len(plain))
    if len(orange) > allowed:
        orange = spread(orange, max(1, allowed))
    sds = plain + orange

    groups = sorted({i["group"] for i in sds})
    # Whole groups go to validation, in hash order, until ~--sds-val-fraction of the
    # SeaDronesSee crops (at least three groups) is held out.
    sizes = Counter(i["group"] for i in sds)
    target = args.sds_val_fraction * len(sds)
    val_groups, held = set(), 0
    for group in sorted(groups, key=lambda g: hashlib.sha256(g.encode()).hexdigest()):
        if (len(val_groups) >= 3 and held >= target) or held + sizes[group] > 1.6 * target:
            continue
        val_groups.add(group)
        held += sizes[group]
    for item in sds:
        item["split"] = "validation" if item["group"] in val_groups else "train"
    items = [dict(i, role="desktop_real_photo") for i in desktop] + sds
    if {i["group"] for i in items if i["split"] == "train"} & \
            {i["group"] for i in items if i["split"] == "validation"}:
        raise ValueError("a source group appears in both splits")

    (args.output / "manifest.json").write_text(json.dumps({"items": items}, indent=2) + "\n")
    (args.output / "decisions.json").write_text(
        json.dumps({i["filename"]: True for i in items}, indent=2) + "\n")
    (args.output / "captions.json").write_text(
        json.dumps({i["filename"]: i["caption"] for i in items}, indent=2) + "\n")
    summary = {
        "total": len(items), "desktop": len(desktop), "sds": len(sds),
        "sds_orange_jacket": len(orange), "sds_groups": len(groups),
        "train": sum(i["split"] == "train" for i in items),
        "validation": sum(i["split"] == "validation" for i in items),
        "sds_val_groups": sorted(val_groups),
        "sds_per_group": dict(Counter(i["group"] for i in sds)),
    }
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")

    tiles = []
    for item in items:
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
        tag = "D" if item["role"] == "desktop_real_photo" else "S"
        cv2.putText(tile, f"{tag} {item['filename'][:-4]}", (3, 194),
                    cv2.FONT_HERSHEY_SIMPLEX, .38, (30, 30, 30), 1, cv2.LINE_AA)
        tiles.append(tile)
    columns = 6
    for page, offset in enumerate(range(0, len(tiles), 42)):
        chunk = tiles[offset:offset + 42]
        chunk += [np.zeros_like(tiles[0])] * ((-len(chunk)) % columns)
        sheet = np.vstack([np.hstack(chunk[i:i + columns]) for i in range(0, len(chunk), columns)])
        cv2.imwrite(str(args.output / f"kept_{page:02d}.jpg"), sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])
    print(json.dumps({k: v for k, v in summary.items() if k != "sds_per_group"}), flush=True)


if __name__ == "__main__":
    main()
