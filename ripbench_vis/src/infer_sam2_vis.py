#!/usr/bin/env python3
"""Detector-prompted SAM 2 Memory Video Segmentation hybrid on RipBench val videos."""
import argparse
import json
import os
import pathlib
from collections import defaultdict

os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")
os.environ.setdefault("HF_HUB_OFFLINE", "1")

import cv2
import numpy as np
import torch
from pycocotools import mask as mask_utils
from transformers import Sam2VideoModel, Sam2VideoProcessor

DATA_ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "ripbench"


def encode_mask(mask_bool):
    rle = mask_utils.encode(np.asfortranarray(mask_bool.astype(np.uint8)))
    rle["counts"] = rle["counts"].decode("utf-8")
    return rle


def decode_rle_or_poly(seg, h, w):
    if isinstance(seg, dict):
        rle = seg if not isinstance(seg.get("counts"), list) else mask_utils.frPyObjects(seg, h, w)
    else:
        rles = mask_utils.frPyObjects(seg, h, w)
        rle = mask_utils.merge(rles) if isinstance(rles, list) else rles
    return mask_utils.decode(rle).astype(bool)


def mask_iou(a, b):
    inter = np.logical_and(a, b).sum()
    if inter == 0:
        return 0.0
    return float(inter / np.logical_or(a, b).sum())


def run_sam2_hybrid(
    proposal_json,
    sam2_id,
    out_json,
    prompt_conf=0.20,
    reprompt_every=8,
    max_objs=3,
    vid_limit=0,
    img_root=None,
    min_hits=1,
    max_missed=999,
):
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    dtype = torch.bfloat16 if device.type == "cuda" else torch.float32
    processor = Sam2VideoProcessor.from_pretrained(sam2_id)
    model = Sam2VideoModel.from_pretrained(sam2_id).to(device, dtype=dtype).eval()

    with open(DATA_ROOT / "labels/instance_segmentation/coco/val.json") as f:
        coco = json.load(f)
    with open(DATA_ROOT / "labels/video_instance_segmentation/ytvis_sparse/val.json") as f:
        ytvis = json.load(f)
    with open(proposal_json) as f:
        proposals = json.load(f)

    by_img = defaultdict(list)
    for p in proposals:
        if float(p["score"]) >= prompt_conf:
            by_img[p["image_id"]].append(p)
    for lst in by_img.values():
        lst.sort(key=lambda x: -float(x["score"]))

    fn_to_img = {im["file_name"]: im for im in coco["images"]}
    videos = ytvis["videos"][:vid_limit] if vid_limit > 0 else ytvis["videos"]
    img_base = pathlib.Path(img_root) if img_root else (DATA_ROOT / "images")
    preds = []

    for vi, v in enumerate(videos):
        fnames = v["file_names"]
        session = processor.init_video_session(
            inference_device=device,
            inference_state_device="cpu",
            video_storage_device="cpu",
            max_vision_features_cache_size=1,
            dtype=dtype,
        )
        active_objs = {}  # obj_id -> {"last_mask": bool_arr, "prompt_score": float, "hits": int, "missed": int}
        next_obj_id = 1
        started = False
        vid_preds = defaultdict(list)

        for t, fn in enumerate(fnames):
            im_info = fn_to_img[fn]
            h, w = im_info["height"], im_info["width"]
            img_bgr = cv2.imread(str(img_base / fn))
            img_rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
            proc_frame = processor(images=img_rgb, return_tensors="pt")
            frame_tensor = proc_frame.pixel_values[0].to(device, dtype=dtype)

            props = by_img.get(im_info["id"], [])[:max_objs]
            if not started:
                if not props:
                    continue
                frame_idx = session.add_new_frame(frame_tensor)
                masks_in, obj_ids = [], []
                for pr in props:
                    m = decode_rle_or_poly(pr["segmentation"], h, w)
                    if not m.any():
                        continue
                    oid = next_obj_id
                    next_obj_id += 1
                    masks_in.append(m.astype(np.float32))
                    obj_ids.append(oid)
                    active_objs[oid] = {"last_mask": m, "prompt_score": float(pr["score"]), "hits": 1, "missed": 0}
                if not obj_ids:
                    continue
                processor.add_inputs_to_inference_session(
                    session, frame_idx=frame_idx, obj_ids=obj_ids, input_masks=masks_in
                )
                with torch.inference_mode():
                    out = model(session, frame_idx=frame_idx)
                started = True
            else:
                new_masks, new_ids = [], []
                matched_oids = set()
                reprompt = bool(props and (t % reprompt_every == 0 or len(active_objs) < max_objs))
                for pr in props:
                    pm = decode_rle_or_poly(pr["segmentation"], h, w)
                    if not pm.any():
                        continue
                    best_oid, best_iou = None, 0.0
                    for oid, info in active_objs.items():
                        ov = mask_iou(pm, info["last_mask"])
                        if ov > best_iou:
                            best_iou, best_oid = ov, oid
                    if best_oid is not None and best_iou >= 0.30:
                        matched_oids.add(best_oid)
                        active_objs[best_oid]["hits"] += 1
                        active_objs[best_oid]["missed"] = 0
                    if reprompt:
                        if best_oid is not None and best_iou >= 0.35:
                            if t % reprompt_every == 0:
                                new_masks.append(pm.astype(np.float32))
                                new_ids.append(best_oid)
                                active_objs[best_oid]["prompt_score"] = max(
                                    active_objs[best_oid]["prompt_score"], float(pr["score"])
                                )
                        elif len(active_objs) + len(new_ids) < max_objs and float(pr["score"]) >= prompt_conf:
                            oid = next_obj_id
                            next_obj_id += 1
                            new_masks.append(pm.astype(np.float32))
                            new_ids.append(oid)
                            active_objs[oid] = {"last_mask": pm, "prompt_score": float(pr["score"]), "hits": 1, "missed": 0}
                for oid, info in active_objs.items():
                    if oid not in matched_oids:
                        info["missed"] += 1
                if new_ids:
                    frame_idx = session.add_new_frame(frame_tensor)
                    processor.add_inputs_to_inference_session(
                        session, frame_idx=frame_idx, obj_ids=new_ids, input_masks=new_masks
                    )
                    with torch.inference_mode():
                        out = model(session, frame_idx=frame_idx)
                else:
                    with torch.inference_mode():
                        out = model(session, frame=frame_tensor)

            post = processor.post_process_masks(
                [out.pred_masks], original_sizes=[[h, w]], binarize=True
            )[0]
            obj_logits = out.object_score_logits.float().cpu().numpy().reshape(-1)
            for idx_o, oid in enumerate(out.object_ids):
                m_bool = post[idx_o, 0].cpu().numpy().astype(bool)
                if not m_bool.any():
                    continue
                sam_prob = float(1.0 / (1.0 + np.exp(-obj_logits[idx_o])))
                info = active_objs[oid]
                if info["missed"] > max_missed:
                    continue
                p_sc = info["prompt_score"]
                score = float(sam_prob * (0.65 + 0.35 * p_sc))
                info["last_mask"] = m_bool
                vid_preds[oid].append({
                    "image_id": im_info["id"],
                    "category_id": 1,
                    "segmentation": encode_mask(m_bool),
                    "score": score,
                    "track_id": int(oid),
                })

        for oid, items in vid_preds.items():
            if active_objs[oid]["hits"] >= min_hits:
                preds.extend(items)

        if (vi + 1) % 5 == 0 or (vi + 1) == len(videos):
            print(f"[sam2] processed {vi + 1}/{len(videos)} videos ({len(preds)} preds)", flush=True)

    pathlib.Path(out_json).parent.mkdir(parents=True, exist_ok=True)
    with open(out_json, "w") as f:
        json.dump(preds, f)
    print(f"Saved {len(preds)} SAM2 predictions to {out_json}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--proposals", required=True)
    p.add_argument("--sam2-id", default="facebook/sam2.1-hiera-tiny")
    p.add_argument("--out", required=True)
    p.add_argument("--prompt-conf", type=float, default=0.20)
    p.add_argument("--reprompt-every", type=int, default=8)
    p.add_argument("--img-root", default=None)
    p.add_argument("--min-hits", type=int, default=1)
    p.add_argument("--max-missed", type=int, default=999)
    p.add_argument("--vid-limit", type=int, default=0)
    args = p.parse_args()
    run_sam2_hybrid(
        args.proposals, args.sam2_id, args.out, args.prompt_conf, args.reprompt_every,
        vid_limit=args.vid_limit, img_root=args.img_root, min_hits=args.min_hits, max_missed=args.max_missed
    )


if __name__ == "__main__":
    main()
