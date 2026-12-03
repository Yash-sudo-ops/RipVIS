#!/usr/bin/env python3
"""Run Mask2Former spatial and MinVIS (query cosine Hungarian matching + TCA) on val."""
import argparse
import json
import os
import pathlib
from collections import defaultdict

os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")

import cv2
import numpy as np
import torch
import torch.nn.functional as F
from pycocotools import mask as mask_utils
from scipy.optimize import linear_sum_assignment
from transformers import Mask2FormerForUniversalSegmentation, Mask2FormerImageProcessor

DATA_ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "ripbench"


def encode_mask(mask_bool):
    rle = mask_utils.encode(np.asfortranarray(mask_bool.astype(np.uint8)))
    rle["counts"] = rle["counts"].decode("utf-8")
    return rle


def run_minvis(ckpt_dir, img_size, conf_floor, out_spatial, out_minvis, out_tca, vid_limit=0, img_root=None):
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    processor = Mask2FormerImageProcessor.from_pretrained(ckpt_dir)
    model = Mask2FormerForUniversalSegmentation.from_pretrained(ckpt_dir).to(device).eval()

    with open(DATA_ROOT / "labels/instance_segmentation/coco/val.json") as f:
        coco = json.load(f)
    with open(DATA_ROOT / "labels/video_instance_segmentation/ytvis_sparse/val.json") as f:
        ytvis = json.load(f)
    fn_to_img = {im["file_name"]: im for im in coco["images"]}
    videos = ytvis["videos"][:vid_limit] if vid_limit > 0 else ytvis["videos"]
    img_base = pathlib.Path(img_root) if img_root else (DATA_ROOT / "images")

    spatial_preds = []
    minvis_preds = []

    for vi, v in enumerate(videos):
        vid_id = v["id"]
        # Active track bank: track_id -> {"emb": L2-normed tensor (D,), "age": int}
        tracks = {}
        next_tid = 1
        for t, fn in enumerate(v["file_names"]):
            im_info = fn_to_img[fn]
            img_bgr = cv2.imread(str(img_base / fn))
            img_rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
            img_rs = cv2.resize(img_rgb, (img_size, img_size), interpolation=cv2.INTER_LINEAR)
            inputs = processor(images=[img_rs], return_tensors="pt")
            pv = inputs["pixel_values"].to(device)
            pm = inputs["pixel_mask"].to(device)
            with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=(device.type == "cuda")):
                out = model(pixel_values=pv, pixel_mask=pm, output_hidden_states=True)

            probs = out.class_queries_logits[0].float().softmax(-1)[:, 0]  # (Q,) prob of rip_current
            q_emb = F.normalize(out.transformer_decoder_last_hidden_state[0].float(), dim=-1)  # (Q, D)
            mask_logits = out.masks_queries_logits[0].float()  # (Q, H_m, W_m)

            keep_idx = torch.where(probs >= conf_floor)[0]
            if len(keep_idx) == 0:
                for tid in list(tracks.keys()):
                    tracks[tid]["age"] += 1
                    if tracks[tid]["age"] > 10:
                        del tracks[tid]
                continue

            # Sort kept queries by score descending, take top 15
            scores = probs[keep_idx]
            order = torch.argsort(scores, descending=True)[:15]
            keep_idx = keep_idx[order]

            h, w = im_info["height"], im_info["width"]
            up_masks = F.interpolate(
                mask_logits[keep_idx].unsqueeze(0), size=(h, w), mode="bilinear", align_corners=False
            )[0] > 0.0
            up_masks_np = up_masks.cpu().numpy()
            kept_scores = probs[keep_idx].cpu().numpy()
            kept_embs = q_emb[keep_idx].cpu().numpy()

            # MinVIS bipartite Hungarian matching on cosine similarity of decoder query embeddings
            assigned_tids = [None] * len(keep_idx)
            if tracks:
                tids = list(tracks.keys())
                bank = np.stack([tracks[tid]["emb"] for tid in tids], axis=0)  # (M, D)
                sim = kept_embs @ bank.T  # (K, M)
                row_ind, col_ind = linear_sum_assignment(-sim)
                for r, c in zip(row_ind, col_ind):
                    if sim[r, c] >= 0.45:
                        tid = tids[c]
                        assigned_tids[r] = tid
                        # EMA update of track embedding when score is reasonably confident
                        alpha = 0.3 if kept_scores[r] >= 0.05 else 0.1
                        new_emb = (1 - alpha) * tracks[tid]["emb"] + alpha * kept_embs[r]
                        tracks[tid] = {"emb": new_emb / (np.linalg.norm(new_emb) + 1e-8), "age": 0}

            for tid in list(tracks.keys()):
                if tid not in assigned_tids:
                    tracks[tid]["age"] += 1
                    if tracks[tid]["age"] > 10:
                        del tracks[tid]

            for r in range(len(keep_idx)):
                m_bool = up_masks_np[r]
                if not m_bool.any():
                    continue
                if assigned_tids[r] is None:
                    assigned_tids[r] = next_tid
                    tracks[next_tid] = {"emb": kept_embs[r], "age": 0}
                    next_tid += 1
                rle = encode_mask(m_bool)
                base_item = {
                    "image_id": im_info["id"],
                    "category_id": 1,
                    "segmentation": rle,
                    "score": float(kept_scores[r]),
                }
                spatial_preds.append(base_item)
                minvis_preds.append({**base_item, "track_id": int(assigned_tids[r]), "_vid": vid_id, "_t": t})

        if (vi + 1) % 10 == 0 or (vi + 1) == len(videos):
            print(f"[minvis] processed {vi + 1}/{len(videos)} videos ({len(minvis_preds)} preds)", flush=True)

    # Write spatial + minvis
    for path, data in ((out_spatial, spatial_preds), (out_minvis, [{k: v for k, v in p.items() if not k.startswith("_")} for p in minvis_preds])):
        if path:
            pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w") as f:
                json.dump(data, f)

    if out_tca:
        from infer_yolo_vis import apply_tca_hysteresis
        tca_preds = apply_tca_hysteresis(minvis_preds, None, None)
        pathlib.Path(out_tca).parent.mkdir(parents=True, exist_ok=True)
        with open(out_tca, "w") as f:
            json.dump(tca_preds, f)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ckpt", required=True)
    p.add_argument("--img-size", type=int, default=512)
    p.add_argument("--conf", type=float, default=0.01)
    p.add_argument("--out-spatial", required=True)
    p.add_argument("--out-minvis", required=True)
    p.add_argument("--out-tca", default=None)
    p.add_argument("--img-root", default=None)
    p.add_argument("--vid-limit", type=int, default=0)
    args = p.parse_args()
    run_minvis(args.ckpt, args.img_size, args.conf, args.out_spatial, args.out_minvis, args.out_tca, args.vid_limit, args.img_root)


if __name__ == "__main__":
    main()
