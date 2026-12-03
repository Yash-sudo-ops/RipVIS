#!/usr/bin/env python3
"""Run Ultralytics seg model on RipBench val videos across spatial & VIS trackers."""
import argparse
import json
import os
import pathlib
from collections import defaultdict

os.environ.setdefault("YOLO_CONFIG_DIR", "/tmp/Ultralytics")
os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")

import cv2
import numpy as np
from pycocotools import mask as mask_utils
from ultralytics import YOLO

DATA_ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "ripbench"


def encode_mask(mask_bool):
    rle = mask_utils.encode(np.asfortranarray(mask_bool.astype(np.uint8)))
    rle["counts"] = rle["counts"].decode("utf-8")
    return rle


def apply_tca_hysteresis(preds, vid_to_fnames, img_lookup, window=5, boost=0.15, min_track_len=2):
    """Temporal Confidence Aggregation + hysteresis smoothing per track on video sequences."""
    # Group by (vid_id, track_id)
    by_track = defaultdict(list)
    for p in preds:
        by_track[(p["_vid"], p["track_id"])].append(p)

    # Video-level tracklet smoothing + orphan 1-frame FP penalty
    out = []
    half = window // 2
    for (vid, tid), items in by_track.items():
        if len(items) < min_track_len:
            # Penalize isolated single-frame blips heavily (helps suppress surf FPs on no-rip videos)
            for p in items:
                np_item = {k: v for k, v in p.items() if not k.startswith("_")}
                np_item["score"] = float(p["score"] * 0.4)
                out.append(np_item)
            continue

        items.sort(key=lambda x: x["_t"])
        t_to_item = {p["_t"]: p for p in items}
        ts = sorted(t_to_item.keys())
        max_sc = max(p["score"] for p in items)
        mean_sc = float(np.mean([p["score"] for p in items]))

        for t in ts:
            cur = t_to_item[t]
            win_scores = [t_to_item[tt]["score"] for tt in ts if abs(tt - t) <= half]
            local_mean = float(np.mean(win_scores))
            # Boost supported frames inside strong persistent tracks; smooth noise
            agg = 0.55 * cur["score"] + 0.30 * local_mean + boost * min(max_sc, 0.8) + 0.05 * mean_sc
            np_item = {k: v for k, v in cur.items() if not k.startswith("_")}
            np_item["score"] = float(min(max(agg, 0.0), 0.999))
            out.append(np_item)
    return out


def run_mode(weights, mode, imgsz, conf_floor, out_json, vid_limit=0, tracker_yaml=None, tca_out=None, img_root=None):
    with open(DATA_ROOT / "labels/instance_segmentation/coco/val.json") as f:
        coco = json.load(f)
    with open(DATA_ROOT / "labels/video_instance_segmentation/ytvis_sparse/val.json") as f:
        ytvis = json.load(f)

    fn_to_img = {im["file_name"]: im for im in coco["images"]}
    videos = ytvis["videos"][:vid_limit] if vid_limit > 0 else ytvis["videos"]
    img_base = pathlib.Path(img_root) if img_root else (DATA_ROOT / "images")

    model = YOLO(weights)
    preds = []
    tracker_cfg = tracker_yaml or ("bytetrack.yaml" if mode == "bytetrack" else "botsort.yaml")

    for vi, v in enumerate(videos):
        vid_id = v["id"]
        pred = getattr(model, "predictor", None)
        if mode != "spatial" and pred is not None and hasattr(pred, "trackers"):
            delattr(pred, "trackers")
        for t, fn in enumerate(v["file_names"]):
            im_info = fn_to_img[fn]
            img_path = str(img_base / fn)
            if mode == "spatial":
                res = model.predict(img_path, imgsz=imgsz, conf=conf_floor, iou=0.6, verbose=False)[0]
            else:
                res = model.track(
                    img_path,
                    imgsz=imgsz,
                    conf=conf_floor,
                    iou=0.6,
                    persist=True,
                    tracker=tracker_cfg,
                    verbose=False,
                )[0]
            if res.masks is None or len(res.boxes) == 0:
                continue
            masks = res.masks.data.cpu().numpy()
            confs = res.boxes.conf.cpu().numpy()
            ids = res.boxes.id.cpu().numpy().astype(int) if (mode != "spatial" and res.boxes.id is not None) else None
            h, w = im_info["height"], im_info["width"]
            for k in range(len(confs)):
                m = masks[k]
                if m.shape[0] != h or m.shape[1] != w:
                    m = cv2.resize(m, (w, h), interpolation=cv2.INTER_NEAREST)
                m_bool = m > 0.5
                if not m_bool.any():
                    continue
                item = {
                    "image_id": im_info["id"],
                    "category_id": 1,
                    "segmentation": encode_mask(m_bool),
                    "score": float(confs[k]),
                    "_vid": vid_id,
                    "_t": t,
                }
                if ids is not None:
                    item["track_id"] = int(ids[k])
                elif mode != "spatial":
                    item["track_id"] = int(100000 + t * 100 + k)
                preds.append(item)
        if (vi + 1) % 10 == 0 or (vi + 1) == len(videos):
            print(f"[{mode}] processed {vi + 1}/{len(videos)} videos ({len(preds)} preds)")

    if tca_out:
        tca_preds = apply_tca_hysteresis(preds, None, None)
        pathlib.Path(tca_out).parent.mkdir(parents=True, exist_ok=True)
        with open(tca_out, "w") as f:
            json.dump(tca_preds, f)
        print(f"Saved {len(tca_preds)} TCA predictions to {tca_out}")

    if mode == "tca":
        preds_out = apply_tca_hysteresis(preds, None, None)
    else:
        preds_out = [{k: v for k, v in p.items() if not k.startswith("_")} for p in preds]

    out_path = pathlib.Path(out_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(preds_out, f)
    print(f"Saved {len(preds_out)} predictions to {out_path}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--weights", required=True)
    p.add_argument("--mode", choices=["spatial", "bytetrack", "botsort", "tca"], required=True)
    p.add_argument("--imgsz", type=int, default=640)
    p.add_argument("--conf", type=float, default=0.005)
    p.add_argument("--out", required=True)
    p.add_argument("--tracker-yaml", default=None)
    p.add_argument("--tca-out", default=None)
    p.add_argument("--img-root", default=None)
    p.add_argument("--vid-limit", type=int, default=0)
    args = p.parse_args()
    run_mode(args.weights, args.mode, args.imgsz, args.conf, args.out, args.vid_limit, args.tracker_yaml, args.tca_out, args.img_root)


if __name__ == "__main__":
    main()
