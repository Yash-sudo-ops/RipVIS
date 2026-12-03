#!/usr/bin/env python3
"""Cross-family mask-level fusion between Transformer MinVIS-TCA and YOLO dense_flow."""
import argparse
import json
import pathlib
from collections import defaultdict

import numpy as np
from pycocotools import mask as mask_utils

DATA_ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "ripbench"


def fuse(primary_json, aux_json, out_json, aux_min=0.05, agree_bonus=0.12, solo_decay=0.90, aux_solo=0.18):
    with open(primary_json) as f:
        prim = json.load(f)
    with open(aux_json) as f:
        aux = json.load(f)
    with open(DATA_ROOT / "labels/instance_segmentation/coco/val.json") as f:
        val_coco = json.load(f)

    p_by_img = defaultdict(list)
    for p in prim:
        p_by_img[p["image_id"]].append(p)
    a_by_img = defaultdict(list)
    for p in aux:
        if float(p["score"]) >= aux_min:
            a_by_img[p["image_id"]].append(p)

    fused = []
    for im in val_coco["images"]:
        iid = im["id"]
        ps = p_by_img.get(iid, [])
        ax = a_by_img.get(iid, [])
        if ps and ax:
            iou = mask_utils.iou([p["segmentation"] for p in ps], [a["segmentation"] for a in ax], [0] * len(ax))
            matched_ax = set()
            for i, p in enumerate(ps):
                j = int(np.argmax(iou[i]))
                sc_p = float(p["score"])
                if iou[i, j] >= 0.30:
                    matched_ax.add(j)
                    sc_a = float(ax[j]["score"])
                    sc = min(0.999, max(sc_p, 0.7 * sc_p + 0.3 * sc_a) + agree_bonus * min(1.0, sc_a * 2.0))
                else:
                    sc = sc_p * solo_decay
                item = dict(p)
                item["score"] = float(sc)
                fused.append(item)
            for j, a in enumerate(ax):
                if j not in matched_ax and float(a["score"]) >= aux_solo:
                    item = dict(a)
                    item["score"] = float(float(a["score"]) * 0.85)
                    if "track_id" in item:
                        item["track_id"] = int(100000 + item["track_id"])
                    fused.append(item)
        else:
            for p in ps:
                item = dict(p)
                item["score"] = float(float(p["score"]) * solo_decay)
                fused.append(item)
            for a in ax:
                if float(a["score"]) >= aux_solo:
                    item = dict(a)
                    item["score"] = float(float(a["score"]) * 0.85)
                    if "track_id" in item:
                        item["track_id"] = int(100000 + item["track_id"])
                    fused.append(item)

    pathlib.Path(out_json).parent.mkdir(parents=True, exist_ok=True)
    with open(out_json, "w") as f:
        json.dump(fused, f)
    print(f"Saved {len(fused)} fused predictions to {out_json}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--primary", required=True)
    p.add_argument("--aux", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--aux-solo", type=float, default=0.18)
    args = p.parse_args()
    fuse(args.primary, args.aux, args.out, aux_solo=args.aux_solo)


if __name__ == "__main__":
    main()
