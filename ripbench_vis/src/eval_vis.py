#!/usr/bin/env python3
"""Unified evaluator for RipBench VIS: official frame-level F2/AP + 3D YTVIS track AP + strata."""
import argparse
import csv
import json
import os
import sys
from collections import defaultdict

import numpy as np
from pycocotools.coco import COCO
from pycocotools import mask as mask_utils

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "ripbench"))
sys.path.insert(0, os.path.join(ROOT, "tooling", "eval"))
import evaluate_detection as ed  # noqa: E402


def _to_rle(seg, h, w):
    if isinstance(seg, dict):
        if isinstance(seg.get("counts"), list):
            rle = mask_utils.frPyObjects(seg, h, w)
        else:
            rle = dict(seg)
    else:
        rles = mask_utils.frPyObjects(seg, h, w)
        rle = mask_utils.merge(rles) if isinstance(rles, list) else rles
    if isinstance(rle.get("counts"), bytes):
        rle["counts"] = rle["counts"].decode("utf-8")
    return rle


def _normalize_preds(preds, gt_coco):
    out = []
    for p in preds:
        im = gt_coco.imgs[p["image_id"]]
        rle = _to_rle(p["segmentation"], im["height"], im["width"])
        np_item = dict(p)
        np_item["segmentation"] = rle
        out.append(np_item)
    return out


def _eval_ytvis_tracks(ytvis_gt, img_id_to_vf, preds, conf_thr):
    """Evaluate 3D spatiotemporal tube AP and F2@0.50 on YouTube-VIS sparse val."""
    # Group GT tracks per video: vid -> list of (track_id, {t: rle}, total_area)
    gt_tracks = defaultdict(list)
    vid_dims = {v["id"]: (v["height"], v["width"]) for v in ytvis_gt["videos"]}
    for ann in ytvis_gt["annotations"]:
        vid = ann["video_id"]
        h, w = vid_dims[vid]
        frames = {}
        area = 0.0
        for t, seg in enumerate(ann["segmentations"]):
            if seg is not None:
                rle = _to_rle(seg, h, w)
                frames[t] = rle
                area += float(mask_utils.area(rle))
        if frames:
            gt_tracks[vid].append((ann["id"], frames, area))

    # Group pred instances into tracks by (vid, track_id); untracked preds get unique per-frame id
    pred_tracks = defaultdict(list)  # (vid, tid) -> list of (t, rle, score)
    for idx, p in enumerate(preds):
        vid, t = img_id_to_vf[p["image_id"]]
        tid = p.get("track_id", f"_untracked_{idx}")
        h, w = vid_dims[vid]
        rle = _to_rle(p["segmentation"], h, w)
        pred_tracks[(vid, tid)].append((t, rle, float(p["score"])))

    # Build track objects with mean score and filtered frames at conf_thr
    def _build_tracks(use_thr):
        tracks = []
        for (vid, tid), items in pred_tracks.items():
            kept = [x for x in items if not use_thr or x[2] >= conf_thr]
            if not kept:
                continue
            # If duplicate frame in same track, keep highest-score mask
            by_t = {}
            for t, rle, sc in kept:
                if t not in by_t or sc > by_t[t][1]:
                    by_t[t] = (rle, sc)
            score = float(np.mean([v[1] for v in by_t.values()]))
            area = float(sum(mask_utils.area(v[0]) for v in by_t.values()))
            tracks.append({"vid": vid, "tid": tid, "score": score,
                           "frames": {t: v[0] for t, v in by_t.items()}, "area": area})
        tracks.sort(key=lambda x: -x["score"])
        return tracks

    def _viou(pt, gt_frames, gt_area):
        inter = 0.0
        for t, prle in pt["frames"].items():
            grle = gt_frames.get(t)
            if grle is not None:
                inter += float(mask_utils.area(mask_utils.merge([prle, grle], intersect=True)))
        union = pt["area"] + gt_area - inter
        return inter / union if union > 0 else 0.0

    # 1. Threshold-free VIS AP (50:95)
    all_tracks = _build_tracks(use_thr=False)
    n_gt_total = sum(len(v) for v in gt_tracks.values())
    viou_cache = {}
    for pi, pt in enumerate(all_tracks):
        gts = gt_tracks.get(pt["vid"], [])
        viou_cache[pi] = [_viou(pt, gf, ga) for _, gf, ga in gts]

    aps = []
    for thr in ed.IOU_THRESHOLDS:
        matched = {vid: np.zeros(len(gts), dtype=bool) for vid, gts in gt_tracks.items()}
        tp = np.zeros(len(all_tracks), dtype=np.float64)
        fp = np.zeros(len(all_tracks), dtype=np.float64)
        for pi, pt in enumerate(all_tracks):
            vid = pt["vid"]
            ious = viou_cache[pi]
            if not ious:
                fp[pi] = 1.0
                continue
            m = matched[vid]
            best_j, best_iou = -1, thr - 1e-12
            for j, val in enumerate(ious):
                if not m[j] and val >= best_iou:
                    best_iou, best_j = val, j
            if best_j >= 0:
                m[best_j] = True
                tp[pi] = 1.0
            else:
                fp[pi] = 1.0
        tp_c, fp_c = np.cumsum(tp), np.cumsum(fp)
        rec = tp_c / max(n_gt_total, 1)
        prec = tp_c / np.maximum(tp_c + fp_c, 1e-12)
        for i in range(len(prec) - 2, -1, -1):
            prec[i] = max(prec[i], prec[i + 1])
        r_grid = np.linspace(0.0, 1.0, 101)
        inds = np.searchsorted(rec, r_grid, side="left")
        p_interp = np.array([prec[i] if i < len(prec) else 0.0 for i in inds])
        aps.append(float(np.mean(p_interp)))

    # 2. Track F2@0.50 + fragmentation at conf_thr
    thr_tracks = _build_tracks(use_thr=True)
    matched50 = {vid: np.zeros(len(gts), dtype=bool) for vid, gts in gt_tracks.items()}
    tp50 = fp50 = 0
    gt_overlapped_by = defaultdict(set)
    for pt in thr_tracks:
        vid = pt["vid"]
        gts = gt_tracks.get(vid, [])
        if not gts:
            fp50 += 1
            continue
        ious = [_viou(pt, gf, ga) for _, gf, ga in gts]
        for j, val in enumerate(ious):
            if val >= 0.30:
                gt_overlapped_by[(vid, gts[j][0])].add(pt["tid"])
        m = matched50[vid]
        best_j, best_iou = -1, 0.50 - 1e-12
        for j, val in enumerate(ious):
            if not m[j] and val >= best_iou:
                best_iou, best_j = val, j
        if best_j >= 0:
            m[best_j] = True
            tp50 += 1
        else:
            fp50 += 1
    fn50 = n_gt_total - tp50
    p50 = tp50 / (tp50 + fp50) if (tp50 + fp50) else 0.0
    r50 = tp50 / (tp50 + fn50) if (tp50 + fn50) else 0.0
    frag = float(np.mean([len(gt_overlapped_by[(vid, gid)]) for vid, gts in gt_tracks.items() for gid, _, _ in gts])) if n_gt_total else 0.0

    return {
        "VIS_AP50": aps[0],
        "VIS_AP75": aps[5],
        "VIS_AP50_95": float(np.mean(aps)),
        "VIS_P50": p50,
        "VIS_R50": r50,
        "VIS_F2_50": ed.f_beta(p50, r50, 2.0),
        "VIS_TP50": tp50,
        "VIS_FP50": fp50,
        "VIS_FN50": fn50,
        "mean_pred_tracks_per_gt": frag,
        "n_pred_tracks": len(thr_tracks),
        "n_gt_tracks": n_gt_total,
    }


def _stratified_f2(gt_coco, preds, conf_thr, meta_by_vid):
    """Per-stratum F2@0.50 and no-rip FP frame rate using greedy_match."""
    pred_coco = gt_coco.loadRes(preds) if preds else None
    by_group = defaultdict(lambda: [0, 0, 0])  # [TP, FP, FN]
    norip_frames = 0
    norip_fp_frames = 0
    for img_id in gt_coco.getImgIds():
        fn = gt_coco.imgs[img_id]["file_name"]
        vid = os.path.basename(fn).rsplit("_", 1)[0]
        m = meta_by_vid[vid]
        gt_anns = gt_coco.loadAnns(gt_coco.getAnnIds(imgIds=img_id))
        pred_anns = [a for a in (pred_coco.loadAnns(pred_coco.getAnnIds(imgIds=img_id)) if pred_coco else [])
                     if float(a.get("score", 0.0)) >= conf_thr]
        pred_anns.sort(key=lambda a: -float(a["score"]))
        if m["class"] == "no-rips":
            norip_frames += 1
            if pred_anns:
                norip_fp_frames += 1
        if not pred_anns or not gt_anns:
            tp, fp, fn_cnt = 0, len(pred_anns), len(gt_anns)
        else:
            g_rle = [gt_coco.annToRLE(a) for a in gt_anns]
            p_rle = [pred_coco.annToRLE(a) for a in pred_anns]
            ious = np.atleast_2d(mask_utils.iou(p_rle, g_rle, [0] * len(g_rle)))
            tp, fp, fn_cnt = ed.greedy_match(ious, 0.50)
        for k in (f"viewpoint:{m['viewpoint']}", f"sig:{m['visual_signature']}", f"motion:{m['camera_motion']}"):
            by_group[k][0] += tp
            by_group[k][1] += fp
            by_group[k][2] += fn_cnt
    strata = {}
    for k, (tp, fp, fn_cnt) in sorted(by_group.items()):
        p = tp / (tp + fp) if (tp + fp) else 0.0
        r = tp / (tp + fn_cnt) if (tp + fn_cnt) else 0.0
        strata[k] = {"TP": tp, "FP": fp, "FN": fn_cnt, "P": round(p, 4), "R": round(r, 4),
                     "F2": round(ed.f_beta(p, r, 2.0), 4)}
    strata["no_rip_fp_frame_rate"] = round(norip_fp_frames / max(norip_frames, 1), 4)
    return strata


def evaluate(pred_json, root=ROOT, out_json=None):
    coco_val_path = os.path.join(root, "labels", "instance_segmentation", "coco", "val.json")
    ytvis_val_path = os.path.join(root, "labels", "video_instance_segmentation", "ytvis_sparse", "val.json")
    meta_csv = os.path.join(root, "video_metadata.csv")

    gt_coco = COCO(coco_val_path)
    with open(ytvis_val_path) as f:
        ytvis_gt = json.load(f)
    with open(meta_csv) as f:
        meta_by_vid = {r["video_id"]: r for r in csv.DictReader(f)}
    with open(pred_json) as f:
        preds = _normalize_preds(json.load(f), gt_coco)

    # Frame-level RipBench protocol (unmodified evaluate_detection.py)
    pred_coco = gt_coco.loadRes([dict(p) for p in preds]) if preds else None
    cache = ed.build_cache(gt_coco, pred_coco, "segm")
    sweep = [(c, *ed.evaluate_split(cache, c)) for c in ed.CONF_SWEEP]
    best_conf, best_at50, best_avg = max(sweep, key=lambda s: (s[1]["F2"], s[1]["R"], s[1]["P"], s[0]))
    ap = ed.ap_metrics(gt_coco, [dict(p) for p in preds], "segm")

    # Map COCO image_id -> (ytvis video_id, frame_idx)
    fname_to_vf = {fn: (v["id"], t) for v in ytvis_gt["videos"] for t, fn in enumerate(v["file_names"])}
    img_id_to_vf = {im["id"]: fname_to_vf[im["file_name"]] for im in gt_coco.dataset["images"]}

    vis = _eval_ytvis_tracks(ytvis_gt, img_id_to_vf, preds, best_conf)
    strata = _stratified_f2(gt_coco, [dict(p) for p in preds], best_conf, meta_by_vid)

    report = {
        "pred_json": pred_json,
        "selected_conf": best_conf,
        "frame_metrics": {**ap, "P50": best_at50["P"], "R50": best_at50["R"],
                          "F1_50": best_at50["F1"], "F2_50": best_at50["F2"],
                          "TP50": best_at50["TP"], "FP50": best_at50["FP"], "FN50": best_at50["FN"],
                          "avgF2_50_95": best_avg["F2"]},
        "vis_metrics": vis,
        "strata_at_best_conf": strata,
    }
    if out_json:
        os.makedirs(os.path.dirname(out_json), exist_ok=True)
        with open(out_json, "w") as f:
            json.dump(report, f, indent=2)
    return report


def _self_test():
    """Oracle sanity check: GT val annotations with track_ids must score 1.000 everywhere."""
    ytvis_path = os.path.join(ROOT, "labels", "video_instance_segmentation", "ytvis_sparse", "val.json")
    coco_path = os.path.join(ROOT, "labels", "instance_segmentation", "coco", "val.json")
    with open(ytvis_path) as f:
        ytvis = json.load(f)
    with open(coco_path) as f:
        coco = json.load(f)
    fn_to_img = {im["file_name"]: im["id"] for im in coco["images"]}
    vmap = {v["id"]: v["file_names"] for v in ytvis["videos"]}
    oracle = []
    for ann in ytvis["annotations"]:
        fnames = vmap[ann["video_id"]]
        for t, seg in enumerate(ann["segmentations"]):
            if seg is not None:
                oracle.append({"image_id": fn_to_img[fnames[t]], "category_id": 1,
                               "segmentation": seg, "score": 0.99, "track_id": ann["id"]})
    tmp = "/tmp/oracle_val_preds.json"
    with open(tmp, "w") as f:
        json.dump(oracle, f)
    rep = evaluate(tmp)
    os.remove(tmp)
    assert rep["frame_metrics"]["F2_50"] > 0.999, rep["frame_metrics"]
    assert rep["vis_metrics"]["VIS_AP50_95"] > 0.999, rep["vis_metrics"]
    assert rep["vis_metrics"]["VIS_F2_50"] > 0.999, rep["vis_metrics"]
    print("SELF-TEST PASSED:", json.dumps(rep["frame_metrics"]), json.dumps(rep["vis_metrics"]))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("pred_json", nargs="?")
    p.add_argument("--out", default=None)
    p.add_argument("--self-test", action="store_true")
    args = p.parse_args()
    if args.self_test:
        _self_test()
    elif args.pred_json:
        print(json.dumps(evaluate(args.pred_json, out_json=args.out), indent=2))
    else:
        p.error("Provide pred_json or --self-test")
