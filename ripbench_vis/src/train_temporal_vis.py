#!/usr/bin/env python3
"""DVIS-style Temporal Query Refiner over Mask2Former queries (for 5fps vs dense VIS)."""
import argparse
import json
import os
import pathlib
import re

os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")

import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from pycocotools import mask as mask_utils
from scipy.optimize import linear_sum_assignment
from transformers import Mask2FormerForUniversalSegmentation, Mask2FormerImageProcessor

DATA_ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "ripbench"
FRAME_RE = re.compile(r"^(RipBench-(?:NR-)?\d+)_(\d+)\.\w+$")


def _encode_mask(mask_bool):
    rle = mask_utils.encode(np.asfortranarray(mask_bool.astype(np.uint8)))
    rle["counts"] = rle["counts"].decode("utf-8")
    return rle


def _decode_seg(seg, h, w):
    if isinstance(seg, dict):
        rle = seg if not isinstance(seg.get("counts"), list) else mask_utils.frPyObjects(seg, h, w)
    else:
        rles = mask_utils.frPyObjects(seg, h, w)
        rle = mask_utils.merge(rles) if isinstance(rles, list) else rles
    return mask_utils.decode(rle).astype(bool)


class TemporalQueryRefiner(nn.Module):
    """Refines per-frame Mask2Former query scores and temporal tracking embeddings across clips."""

    def __init__(self, d_query=256, d_model=256, nhead=8, nlayers=2):
        super().__init__()
        self.in_proj = nn.Sequential(
            nn.Linear(d_query + 5, d_model),  # +5 = [prob, cx, cy, bw, bh]
            nn.LayerNorm(d_model),
            nn.GELU(),
        )
        self.time_mlp = nn.Sequential(
            nn.Linear(1, d_model),
            nn.GELU(),
            nn.Linear(d_model, d_model),
        )
        enc_layer = nn.TransformerEncoderLayer(
            d_model=d_model, nhead=nhead, dim_feedforward=d_model * 2, dropout=0.1, batch_first=True
        )
        self.encoder = nn.TransformerEncoder(enc_layer, num_layers=nlayers)
        self.cls_head = nn.Linear(d_model, 1)
        self.id_head = nn.Sequential(nn.Linear(d_model, d_model), nn.GELU(), nn.Linear(d_model, 128))

    def forward(self, feats, rel_t, valid_mask=None):
        # feats: (B, T, K, 261), rel_t: (B, T, 1)
        B, T, K, _ = feats.shape
        x = self.in_proj(feats) + self.time_mlp(rel_t).unsqueeze(2)  # (B, T, K, D)
        x = x.view(B, T * K, -1)
        pad_mask = (~valid_mask.view(B, T * K)) if valid_mask is not None else None
        h = self.encoder(x, src_key_padding_mask=pad_mask).view(B, T, K, -1)
        logits = self.cls_head(h).squeeze(-1)  # (B, T, K)
        emb = F.normalize(self.id_head(h), dim=-1)  # (B, T, K, 128)
        return logits, emb


@torch.no_grad()
def extract_queries(ckpt_dir, ytvis_json, out_cache, img_size=512, top_k=12, is_train=True, max_videos=0, img_root=None):
    """Extract top-K Mask2Former queries per video frame (with GT track matching for train)."""
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    processor = Mask2FormerImageProcessor.from_pretrained(ckpt_dir)
    model = Mask2FormerForUniversalSegmentation.from_pretrained(ckpt_dir).to(device).eval()

    with open(ytvis_json) as f:
        ytvis = json.load(f)
    anns_by_vid = {v["id"]: [] for v in ytvis["videos"]}
    for a in ytvis["annotations"]:
        anns_by_vid[a["video_id"]].append(a)

    videos = ytvis["videos"][:max_videos] if max_videos > 0 else ytvis["videos"]
    img_base = pathlib.Path(img_root) if img_root else (DATA_ROOT / "images")
    cache = []

    for vi, v in enumerate(videos):
        vid_id = v["id"]
        fnames = v["file_names"]
        h_orig, w_orig = v["height"], v["width"]
        v_anns = anns_by_vid[vid_id]

        # Precompute GT masks per frame if train
        gt_frame_tracks = {}
        if is_train and v_anns:
            for t, fn in enumerate(fnames):
                t_gts = []
                for a in v_anns:
                    seg = a["segmentations"][t]
                    if seg is not None:
                        if isinstance(seg, list):
                            sx, sy = 128.0 / float(w_orig), 128.0 / float(h_orig)
                            sc = [[v * (sx if i % 2 == 0 else sy) for i, v in enumerate(poly)] for poly in seg]
                            rles = mask_utils.frPyObjects(sc, 128, 128)
                            mb = mask_utils.decode(mask_utils.merge(rles) if isinstance(rles, list) else rles) > 0
                        else:
                            mb = _decode_seg(seg, h_orig, w_orig)
                            if mb.shape[:2] != (128, 128):
                                mb = cv2.resize(mb.astype(np.uint8), (128, 128), interpolation=cv2.INTER_NEAREST) > 0
                        if mb.any():
                            t_gts.append((a["id"], mb))
                if t_gts:
                    gt_frame_tracks[t] = t_gts

        T = len(fnames)
        q_feats = np.zeros((T, top_k, 261), dtype=np.float16)
        q_gt_tid = np.zeros((T, top_k), dtype=np.int32)  # 0 = bg, >0 = GT track id
        q_gt_pos = np.zeros((T, top_k), dtype=np.float32)  # binary foreground label
        q_rles = [] if not is_train else None
        native_idx = np.zeros((T,), dtype=np.int32)

        for start in range(0, T, 16):
            chunk = fnames[start : start + 16]
            imgs_rs = []
            for b, fn in enumerate(chunk):
                t = start + b
                m_re = FRAME_RE.match(pathlib.Path(fn).name)
                native_idx[t] = int(m_re.group(2)) if m_re else t * 6
                img_bgr = cv2.imread(str(img_base / fn))
                img_rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
                imgs_rs.append(cv2.resize(img_rgb, (img_size, img_size), interpolation=cv2.INTER_LINEAR))
            inputs = processor(images=imgs_rs, return_tensors="pt")
            pv = inputs["pixel_values"].to(device)
            pm = inputs["pixel_mask"].to(device)
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=(device.type == "cuda")):
                out = model(pixel_values=pv, pixel_mask=pm, output_hidden_states=True)

            for b in range(len(chunk)):
                t = start + b
                probs = out.class_queries_logits[b].float().softmax(-1)[:, 0]  # (Q,)
                order = torch.argsort(probs, descending=True)[:top_k]
                kept_probs = probs[order].cpu().numpy()
                kept_emb = F.normalize(out.transformer_decoder_last_hidden_state[b, order].float(), dim=-1).cpu().numpy()
                kept_masks_small = (
                    F.interpolate(out.masks_queries_logits[b, order].float().unsqueeze(0), size=(128, 128), mode="bilinear", align_corners=False)[0]
                    > 0.0
                ).cpu().numpy()

                # Compute normalized mask bbox features [prob, cx, cy, bw, bh]
                geom = np.zeros((top_k, 5), dtype=np.float32)
                geom[:, 0] = kept_probs
                for k in range(top_k):
                    ys, xs = np.where(kept_masks_small[k])
                    if len(xs):
                        geom[k, 1] = float(xs.mean()) / 128.0
                        geom[k, 2] = float(ys.mean()) / 128.0
                        geom[k, 3] = float(xs.max() - xs.min() + 1) / 128.0
                        geom[k, 4] = float(ys.max() - ys.min() + 1) / 128.0
                q_feats[t] = np.concatenate([kept_emb, geom], axis=1).astype(np.float16)

                if is_train:
                    t_gts = gt_frame_tracks.get(t)
                    if t_gts:
                        iou_mat = np.zeros((top_k, len(t_gts)), dtype=np.float32)
                        for k in range(top_k):
                            pmask = kept_masks_small[k]
                            if not pmask.any():
                                continue
                            for g_i, (_, gmask) in enumerate(t_gts):
                                inter = np.logical_and(pmask, gmask).sum()
                                if inter:
                                    iou_mat[k, g_i] = inter / np.logical_or(pmask, gmask).sum()
                        ri, ci = linear_sum_assignment(-iou_mat)
                        for r, c in zip(ri, ci):
                            if iou_mat[r, c] >= 0.25:
                                q_gt_tid[t, r] = t_gts[c][0]
                                q_gt_pos[t, r] = 1.0
                        for k in range(top_k):
                            best_g = int(np.argmax(iou_mat[k]))
                            if iou_mat[k, best_g] >= 0.45 and q_gt_pos[t, k] == 0.0:
                                q_gt_tid[t, k] = t_gts[best_g][0]
                                q_gt_pos[t, k] = 1.0
                else:
                    row_rles = [None] * top_k
                    pos_idx = [k for k in range(top_k) if kept_probs[k] >= 0.003]
                    if pos_idx:
                        up = (
                            F.interpolate(out.masks_queries_logits[b, order[pos_idx]].float().unsqueeze(0), size=(h_orig, w_orig), mode="bilinear", align_corners=False)[0]
                            > 0.0
                        ).cpu().numpy()
                        for j, k in enumerate(pos_idx):
                            if up[j].any():
                                row_rles[k] = _encode_mask(up[j])
                    q_rles.append(row_rles)

        cache.append({
            "vid_id": vid_id,
            "file_names": fnames,
            "native_idx": native_idx,
            "feats": q_feats,
            "gt_tid": q_gt_tid if is_train else None,
            "gt_pos": q_gt_pos if is_train else None,
            "rles": q_rles,
        })
        if (vi + 1) % 5 == 0 or (vi + 1) == len(videos):
            print(f"[extract] {vi + 1}/{len(videos)} videos", flush=True)

    pathlib.Path(out_cache).parent.mkdir(parents=True, exist_ok=True)
    torch.save(cache, out_cache)
    print(f"Saved query cache to {out_cache}")


def train_and_eval(train_cache_path, val_cache_path, out_ckpt, out_preds_json, epochs=15, win=16, batch_size=16, clip_step=1):
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    train_data = torch.load(train_cache_path, weights_only=False)
    val_data = torch.load(val_cache_path, weights_only=False)

    # Build sliding windows of length `win` across train videos (stepped by clip_step to match val FPS span)
    samples = []
    span = win * clip_step
    for vi, item in enumerate(train_data):
        T = len(item["file_names"])
        stride = max(1, (win // 2) * clip_step)
        for off in range(clip_step):
            for s in range(off, max(off + 1, T - span + 1), stride):
                e = min(T, s + span)
                samples.append((vi, s, e, clip_step))
        if T > span and (T - span) % stride != 0:
            samples.append((vi, T - span, T, clip_step))

    model = TemporalQueryRefiner().to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=3e-4, weight_decay=1e-2)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(1, epochs * max(1, len(samples) // batch_size)))

    rng = np.random.default_rng(42)
    K = train_data[0]["feats"].shape[1]

    for ep in range(1, epochs + 1):
        model.train()
        order = rng.permutation(len(samples))
        losses = []
        for i in range(0, len(order), batch_size):
            batch_idx = order[i : i + batch_size]
            B = len(batch_idx)
            feats = torch.zeros((B, win, K, 261), dtype=torch.float32)
            rel_t = torch.zeros((B, win, 1), dtype=torch.float32)
            valid = torch.zeros((B, win, K), dtype=torch.bool)
            gt_pos = torch.zeros((B, win, K), dtype=torch.float32)
            gt_tid = torch.zeros((B, win, K), dtype=torch.long)

            for bi, s_idx in enumerate(batch_idx):
                vi, s, e, cstep = samples[s_idx]
                item = train_data[vi]
                idx_sl = slice(s, e, cstep)
                feats_sl = item["feats"][idx_sl]
                L = len(feats_sl)
                feats[bi, :L] = torch.from_numpy(feats_sl.astype(np.float32))
                n_idx = item["native_idx"][idx_sl].astype(np.float32)
                rel_t[bi, :L, 0] = torch.from_numpy((n_idx - n_idx[0]) / 60.0)
                valid[bi, :L] = True
                gt_pos[bi, :L] = torch.from_numpy(item["gt_pos"][idx_sl])
                gt_tid[bi, :L] = torch.from_numpy(item["gt_tid"][idx_sl])

            feats, rel_t, valid = feats.to(device), rel_t.to(device), valid.to(device)
            gt_pos, gt_tid = gt_pos.to(device), gt_tid.to(device)

            logits, emb = model(feats, rel_t, valid)
            # Recall-aware focal/weighted BCE (pos_weight=2.0 matches F2 priority)
            loss_cls = F.binary_cross_entropy_with_logits(
                logits[valid], gt_pos[valid], pos_weight=torch.tensor(2.0, device=device)
            )

            # Contrastive track-ID loss across positive queries in each clip
            loss_id = torch.tensor(0.0, device=device)
            cnt_id = 0
            for bi in range(B):
                pos_mask = gt_tid[bi] > 0
                if pos_mask.sum() >= 2:
                    e_pos = emb[bi][pos_mask]  # (N, 128)
                    t_pos = gt_tid[bi][pos_mask]  # (N,)
                    same = (t_pos[:, None] == t_pos[None, :]).float()
                    sim = (e_pos @ e_pos.T) / 0.1
                    # Exclude self-similarity on diagonal
                    diag_mask = ~torch.eye(len(t_pos), dtype=torch.bool, device=device)
                    if same[diag_mask].sum() > 0:
                        target_dist = same[diag_mask].view(len(t_pos), -1)
                        row_sum = target_dist.sum(-1)
                        keep_rows = row_sum > 0
                        if keep_rows.any():
                            sim_off = sim[diag_mask].view(len(t_pos), -1)[keep_rows]
                            tgt = target_dist[keep_rows] / row_sum[keep_rows, None]
                            loss_id = loss_id + (-(tgt * F.log_softmax(sim_off, dim=-1)).sum(-1)).mean()
                            cnt_id += 1
            if cnt_id:
                loss_id = loss_id / cnt_id

            loss = loss_cls + 0.25 * loss_id
            opt.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            losses.append(float(loss.item()))
        if ep % 3 == 0 or ep == epochs:
            print(f"[temporal ep {ep}/{epochs}] loss={np.mean(losses):.4f}", flush=True)

    pathlib.Path(out_ckpt).parent.mkdir(parents=True, exist_ok=True)
    torch.save(model.state_dict(), out_ckpt)

    # Inference on val using overlapping temporal windows + refined embedding Hungarian matching
    model.eval()
    with open(DATA_ROOT / "labels/instance_segmentation/coco/val.json") as f:
        coco = json.load(f)
    fn_to_img_id = {im["file_name"]: im["id"] for im in coco["images"]}

    preds = []
    stride = max(1, win // 2)
    for item in val_data:
        T = len(item["file_names"])
        scores_sum = np.zeros((T, K), dtype=np.float32)
        emb_sum = np.zeros((T, K, 128), dtype=np.float32)
        counts = np.zeros((T, 1), dtype=np.float32)

        starts = list(range(0, max(1, T - win + 1), stride))
        if T > win and (T - win) % stride != 0:
            starts.append(T - win)
        with torch.no_grad():
            for s in starts:
                e = min(T, s + win)
                L = e - s
                f_in = torch.from_numpy(item["feats"][s:e].astype(np.float32)).unsqueeze(0).to(device)
                n_idx = item["native_idx"][s:e].astype(np.float32)
                rt = torch.from_numpy((n_idx - n_idx[0]) / 60.0).view(1, L, 1).to(device)
                lg, em = model(f_in, rt)
                # Blend original Mask2Former probability with temporally refined logit
                orig_p = item["feats"][s:e, :, 256].astype(np.float32)
                ref_p = torch.sigmoid(lg[0]).cpu().numpy()
                scores_sum[s:e] += 0.65 * ref_p + 0.35 * orig_p
                emb_sum[s:e] += em[0].cpu().numpy()
                counts[s:e] += 1.0

        avg_scores = scores_sum / np.maximum(counts, 1.0)
        avg_emb = emb_sum / (np.linalg.norm(emb_sum, axis=-1, keepdims=True) + 1e-8)

        tracks = {}
        next_tid = 1
        for t, fn in enumerate(item["file_names"]):
            img_id = fn_to_img_id[fn]
            keep = [k for k in range(K) if avg_scores[t, k] >= 0.01 and item["rles"][t][k] is not None]
            if not keep:
                for tid in list(tracks.keys()):
                    tracks[tid]["age"] += 1
                    if tracks[tid]["age"] > 10:
                        del tracks[tid]
                continue
            embs_t = avg_emb[t, keep]
            assigned = [None] * len(keep)
            if tracks:
                tids = list(tracks.keys())
                bank = np.stack([tracks[tid]["emb"] for tid in tids], axis=0)
                sim = embs_t @ bank.T
                ri, ci = linear_sum_assignment(-sim)
                for r, c in zip(ri, ci):
                    if sim[r, c] >= 0.45:
                        tid = tids[c]
                        assigned[r] = tid
                        ne = 0.7 * tracks[tid]["emb"] + 0.3 * embs_t[r]
                        tracks[tid] = {"emb": ne / (np.linalg.norm(ne) + 1e-8), "age": 0}
            for tid in list(tracks.keys()):
                if tid not in assigned:
                    tracks[tid]["age"] += 1
                    if tracks[tid]["age"] > 10:
                        del tracks[tid]
            for r, k in enumerate(keep):
                if assigned[r] is None:
                    assigned[r] = next_tid
                    tracks[next_tid] = {"emb": embs_t[r], "age": 0}
                    next_tid += 1
                preds.append({
                    "image_id": img_id,
                    "category_id": 1,
                    "segmentation": item["rles"][t][k],
                    "score": float(avg_scores[t, k]),
                    "track_id": int(assigned[r]),
                })

    pathlib.Path(out_preds_json).parent.mkdir(parents=True, exist_ok=True)
    with open(out_preds_json, "w") as f:
        json.dump(preds, f)
    print(f"Saved {len(preds)} refined temporal VIS predictions to {out_preds_json}")


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("extract")
    ex.add_argument("--ckpt", required=True)
    ex.add_argument("--ytvis-json", required=True)
    ex.add_argument("--out", required=True)
    ex.add_argument("--val", action="store_true")
    ex.add_argument("--img-root", default=None)
    ex.add_argument("--img-size", type=int, default=384)
    ex.add_argument("--max-videos", type=int, default=0)

    tr = sub.add_parser("train")
    tr.add_argument("--train-cache", required=True)
    tr.add_argument("--val-cache", required=True)
    tr.add_argument("--out-ckpt", required=True)
    tr.add_argument("--out-preds", required=True)
    tr.add_argument("--epochs", type=int, default=15)
    tr.add_argument("--win", type=int, default=16)
    tr.add_argument("--clip-step", type=int, default=1)

    args = p.parse_args()
    if args.cmd == "extract":
        extract_queries(args.ckpt, args.ytvis_json, args.out, img_size=args.img_size, is_train=(not args.val), max_videos=args.max_videos, img_root=args.img_root)
    else:
        train_and_eval(args.train_cache, args.val_cache, args.out_ckpt, args.out_preds, args.epochs, args.win, clip_step=args.clip_step)


if __name__ == "__main__":
    main()
