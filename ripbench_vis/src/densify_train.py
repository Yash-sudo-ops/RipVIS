#!/usr/bin/env python3
"""Densify RipBench train split from raw videos via SDF or bidirectional DIS-flow interpolation."""
import argparse
import csv
import json
import pathlib
import re

import cv2
import numpy as np
from pycocotools import mask as mask_utils
from scipy.ndimage import distance_transform_edt

DATA_ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "ripbench"
FRAME_RE = re.compile(r"^(RipBench-(?:NR-)?\d+)_(\d+)\.\w+$")


def decode_seg(seg, h, w):
    if isinstance(seg, dict):
        rle = seg if not isinstance(seg.get("counts"), list) else mask_utils.frPyObjects(seg, h, w)
    else:
        rles = mask_utils.frPyObjects(seg, h, w)
        rle = mask_utils.merge(rles) if isinstance(rles, list) else rles
    return mask_utils.decode(rle).astype(bool)


def mask_to_yolo_lines(mask_bool):
    h, w = mask_bool.shape
    contours, _ = cv2.findContours(mask_bool.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    lines = []
    for cnt in contours:
        if len(cnt) < 3 or cv2.contourArea(cnt) < 16:
            continue
        eps = 0.002 * cv2.arcLength(cnt, True)
        approx = cv2.approxPolyDP(cnt, eps, True).reshape(-1, 2)
        if len(approx) < 3:
            continue
        coords = []
        for x, y in approx:
            coords.append(f"{min(max(x / w, 0.0), 1.0):.6f}")
            coords.append(f"{min(max(y / h, 0.0), 1.0):.6f}")
        lines.append("0 " + " ".join(coords))
    return lines


def mask_to_coco_polys(mask_bool):
    contours, _ = cv2.findContours(mask_bool.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    polys = []
    for cnt in contours:
        if len(cnt) < 3 or cv2.contourArea(cnt) < 16:
            continue
        eps = 0.002 * cv2.arcLength(cnt, True)
        approx = cv2.approxPolyDP(cnt, eps, True).reshape(-1, 2)
        if len(approx) >= 3:
            polys.append(approx.astype(float).flatten().tolist())
    return polys


def signed_dist(mask_bool):
    if not mask_bool.any():
        return np.full(mask_bool.shape, -1e3, dtype=np.float32)
    if mask_bool.all():
        return np.full(mask_bool.shape, 1e3, dtype=np.float32)
    pos = distance_transform_edt(mask_bool)
    neg = distance_transform_edt(~mask_bool)
    return (pos - neg).astype(np.float32)


def warp_mask_flow(mask_float, flow):
    h, w = flow.shape[:2]
    grid_x, grid_y = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    map_x = grid_x - flow[..., 0]
    map_y = grid_y - flow[..., 1]
    return cv2.remap(mask_float, map_x, map_y, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def interpolate_pair_sdf(mask_a, mask_b, alphas):
    sa, sb = signed_dist(mask_a), signed_dist(mask_b)
    return [((1.0 - a) * sa + a * sb) > 0.0 for a in alphas]


def interpolate_pair_flow(frames_gray, mask_a, mask_b, step_alphas):
    """Bidirectional chained DIS optical flow between keyframe 0 and keyframe -1."""
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    n = len(frames_gray)
    # Forward propagation 0 -> 1 -> ... -> n-1
    fwd = [mask_a.astype(np.float32)]
    cur = fwd[0]
    for i in range(n - 1):
        flow = dis.calc(frames_gray[i], frames_gray[i + 1], None)
        cur = warp_mask_flow(cur, flow)
        fwd.append(cur)
    # Backward propagation n-1 -> ... -> 0
    bwd = [None] * n
    cur = mask_b.astype(np.float32)
    bwd[-1] = cur
    for i in range(n - 1, 0, -1):
        flow = dis.calc(frames_gray[i], frames_gray[i - 1], None)
        cur = warp_mask_flow(cur, flow)
        bwd[i - 1] = cur
    # Check cycle consistency on endpoint arrival
    fwd_end = fwd[-1] > 0.5
    bwd_start = bwd[0] > 0.5
    iou_end = float(np.logical_and(fwd_end, mask_b).sum() / max(np.logical_or(fwd_end, mask_b).sum(), 1))
    iou_start = float(np.logical_and(bwd_start, mask_a).sum() / max(np.logical_or(bwd_start, mask_a).sum(), 1))
    cycle_iou = 0.5 * (iou_end + iou_start)

    out = []
    for k, a in step_alphas:
        if cycle_iou < 0.30:
            # Fallback to SDF blend when optical flow fails under extreme surf/camera jump
            sa, sb = signed_dist(mask_a), signed_dist(mask_b)
            out.append((((1.0 - a) * sa + a * sb) > 0.0, cycle_iou))
        else:
            blend = (1.0 - a) * fwd[k] + a * bwd[k]
            out.append((blend > 0.5, cycle_iou))
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--method", choices=["sdf", "flow"], default="flow")
    p.add_argument("--sub-step", type=int, default=2, help="Extract every sub-step native frame between keyframes (2=15fps for 30fps)")
    p.add_argument("--max-side", type=int, default=640, help="Resize extracted dense frames for compact storage/fast IO")
    p.add_argument("--max-gap", type=int, default=14, help="Max native frame gap to interpolate across")
    p.add_argument("--out-name", default="dense_flow")
    p.add_argument("--img-tag", default=None, help="Shared image subdir under images/ (defaults to out-name)")
    p.add_argument("--vid-limit", type=int, default=0)
    args = p.parse_args()
    img_tag = args.img_tag or args.out_name

    ytvis_path = DATA_ROOT / "labels/video_instance_segmentation/ytvis_sparse/train.json"
    with open(ytvis_path) as f:
        ytvis = json.load(f)
    with open(DATA_ROOT / "labels/instance_segmentation/coco/train.json") as f:
        orig_coco = json.load(f)
    orig_dims = {im["file_name"]: (im["height"], im["width"]) for im in orig_coco["images"]}

    out_root = pathlib.Path(__file__).resolve().parent.parent / "data" / args.out_name
    img_out_dir = DATA_ROOT / "images" / img_tag
    lbl_out_dir = DATA_ROOT / "labels/instance_segmentation/yolo26/labels" / img_tag
    img_out_dir.mkdir(parents=True, exist_ok=True)
    lbl_out_dir.mkdir(parents=True, exist_ok=True)
    out_root.mkdir(parents=True, exist_ok=True)

    # Index annotations by video_id
    anns_by_vid = {v["id"]: [] for v in ytvis["videos"]}
    for a in ytvis["annotations"]:
        anns_by_vid[a["video_id"]].append(a)

    # Start dense train.txt with all original 5fps train frames
    orig_train_txt = (DATA_ROOT / "labels/instance_segmentation/yolo26/train.txt").read_text().splitlines()
    dense_train_lines = list(orig_train_txt)

    # Also build dense YouTube-VIS JSON for clip/temporal training
    dense_ytvis_videos = []
    dense_ytvis_anns = []
    next_ann_id = 1
    stats = {"added_frames": 0, "added_masks": 0, "mean_cycle_iou": [], "fallbacks": 0}

    videos = ytvis["videos"][:args.vid_limit] if args.vid_limit > 0 else ytvis["videos"]
    for vi, v in enumerate(videos):
        vid_num_id = v["id"]
        fnames = v["file_names"]
        m = FRAME_RE.match(pathlib.Path(fnames[0]).name)
        vid_name = m.group(1)
        cls_dir = "no-rips" if "-NR-" in vid_name else "rips"
        mp4_path = DATA_ROOT / "videos" / cls_dir / f"{vid_name}.mp4"
        if not mp4_path.exists():
            continue

        h_orig, w_orig = v["height"], v["width"]
        scale = min(1.0, args.max_side / max(h_orig, w_orig))
        w_ds, h_ds = max(1, int(round(w_orig * scale))), max(1, int(round(h_orig * scale)))

        # Map sampled frame index -> position in fnames
        kf_native = [int(FRAME_RE.match(pathlib.Path(fn).name).group(2)) for fn in fnames]
        v_anns = anns_by_vid[vid_num_id]

        # Decode keyframe masks at reduced working resolution (h_ds, w_ds)
        kf_masks = {}  # (t_pos, track_id) -> bool mask (h_ds, w_ds)
        for a in v_anns:
            for t_pos, seg in enumerate(a["segmentations"]):
                if seg is not None:
                    mb = decode_seg(seg, h_orig, w_orig)
                    if (h_ds, w_ds) != (h_orig, w_orig):
                        mb = cv2.resize(mb.astype(np.uint8), (w_ds, h_ds), interpolation=cv2.INTER_NEAREST) > 0
                    kf_masks[(t_pos, a["id"])] = mb

        # Collect intermediate native frames to extract
        wanted_pairs = []
        for t_pos in range(len(kf_native) - 1):
            fa, fb = kf_native[t_pos], kf_native[t_pos + 1]
            gap = fb - fa
            if gap <= args.sub_step or gap > args.max_gap:
                continue
            inter = list(range(fa + args.sub_step, fb, args.sub_step))
            if inter:
                wanted_pairs.append((t_pos, fa, fb, inter))

        # Sequential decode of needed frames from mp4 (skip if sdf and JPEGs already exist)
        needed_native = set()
        for _, fa, fb, inter in wanted_pairs:
            if args.method == "flow":
                needed_native.add(fa)
                needed_native.add(fb)
            for f in inter:
                if not (DATA_ROOT / "images" / f"{img_tag}/{cls_dir}/{vid_name}_{f:05d}.jpg").exists():
                    needed_native.add(f)
        decoded = {}
        if needed_native and mp4_path.exists():
            cap = cv2.VideoCapture(str(mp4_path))
            max_f = max(needed_native)
            idx = 0
            while idx <= max_f:
                ok, frame = cap.read()
                if not ok:
                    break
                if idx in needed_native:
                    if (w_ds, h_ds) != (frame.shape[1], frame.shape[0]):
                        frame = cv2.resize(frame, (w_ds, h_ds), interpolation=cv2.INTER_LINEAR)
                    decoded[idx] = frame
                idx += 1
            cap.release()

        # Build dense video sequence in native frame order (original keyframes + generated intermediate frames)
        dense_frames_list = []
        track_segs_dense = {a["id"]: {} for a in v_anns}  # tid -> {frame_rel_path: bool_mask}
        for t_pos, fn in enumerate(fnames):
            dense_frames_list.append((kf_native[t_pos], fn, True))
            for a in v_anns:
                if (t_pos, a["id"]) in kf_masks:
                    track_segs_dense[a["id"]][fn] = kf_masks[(t_pos, a["id"])]

        for t_pos, fa, fb, inter in wanted_pairs:
            if args.method == "flow" and (fa not in decoded or fb not in decoded):
                continue
            seq_gray = None
            if args.method == "flow":
                seq_indices = [fa] + inter + [fb]
                if any(f not in decoded for f in seq_indices):
                    continue
                seq_gray = [cv2.cvtColor(decoded[f], cv2.COLOR_BGR2GRAY) for f in seq_indices]

            # Save intermediate JPEGs if missing
            inter_rel_paths = []
            for f in inter:
                rel_img = f"{img_tag}/{cls_dir}/{vid_name}_{f:05d}.jpg"
                out_jpg = DATA_ROOT / "images" / rel_img
                out_jpg.parent.mkdir(parents=True, exist_ok=True)
                if not out_jpg.exists() and f in decoded:
                    cv2.imwrite(str(out_jpg), decoded[f], [cv2.IMWRITE_JPEG_QUALITY, 90])
                dense_train_lines.append(f"./images/{rel_img}")
                dense_frames_list.append((f, rel_img, False))
                inter_rel_paths.append((f, rel_img))
                stats["added_frames"] += 1

            # Interpolate each track active in both fa and fb
            step_alphas = [(k + 1, (f - fa) / (fb - fa)) for k, f in enumerate(inter)]
            per_inter_yolo = {rel_img: [] for _, rel_img in inter_rel_paths}

            for a in v_anns:
                ma = kf_masks.get((t_pos, a["id"]))
                mb = kf_masks.get((t_pos + 1, a["id"]))
                if ma is None or mb is None:
                    continue
                if args.method == "sdf":
                    alphas = [al for _, al in step_alphas]
                    res_masks = [(m, 1.0) for m in interpolate_pair_sdf(ma, mb, alphas)]
                else:
                    res_masks = interpolate_pair_flow(seq_gray, ma, mb, step_alphas)

                for (_, rel_img), (m_pred, cyc) in zip(inter_rel_paths, res_masks):
                    stats["mean_cycle_iou"].append(cyc)
                    if cyc < 0.30:
                        stats["fallbacks"] += 1
                    if m_pred.any():
                        track_segs_dense[a["id"]][rel_img] = m_pred
                        per_inter_yolo[rel_img].extend(mask_to_yolo_lines(m_pred))
                        stats["added_masks"] += 1

            # Write YOLO label files (empty file for negative frames)
            for _, rel_img in inter_rel_paths:
                out_txt = DATA_ROOT / "labels/instance_segmentation/yolo26/labels" / (
                    pathlib.Path(rel_img).with_suffix(".txt")
                )
                out_txt.parent.mkdir(parents=True, exist_ok=True)
                out_txt.write_text("\n".join(per_inter_yolo[rel_img]) + ("\n" if per_inter_yolo[rel_img] else ""))

        dense_frames_list.sort(key=lambda x: x[0])
        ordered_fnames = [x[1] for x in dense_frames_list]
        dense_ytvis_videos.append({
            "id": vid_num_id,
            "width": w_ds,
            "height": h_ds,
            "length": len(ordered_fnames),
            "file_names": ordered_fnames,
        })
        for a in v_anns:
            segs = []
            bboxes = []
            areas = []
            for fn in ordered_fnames:
                mb = track_segs_dense[a["id"]].get(fn)
                if mb is None or not mb.any():
                    segs.append(None)
                    bboxes.append(None)
                    areas.append(None)
                else:
                    polys = mask_to_coco_polys(mb)
                    if not polys:
                        segs.append(None)
                        bboxes.append(None)
                        areas.append(None)
                    else:
                        ys, xs = np.where(mb)
                        x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())
                        segs.append(polys)
                        bboxes.append([x0, y0, x1 - x0 + 1, y1 - y0 + 1])
                        areas.append(int(mb.sum()))
            dense_ytvis_anns.append({
                "id": next_ann_id,
                "video_id": vid_num_id,
                "category_id": 1,
                "height": h_ds,
                "width": w_ds,
                "length": len(ordered_fnames),
                "iscrowd": 0,
                "segmentations": segs,
                "bboxes": bboxes,
                "areas": areas,
            })
            next_ann_id += 1

        if (vi + 1) % 20 == 0 or (vi + 1) == len(videos):
            print(f"[{args.out_name}] {vi + 1}/{len(videos)} videos | +{stats['added_frames']} frames | +{stats['added_masks']} masks", flush=True)

    (out_root / "train.txt").write_text("\n".join(dense_train_lines) + "\n")
    with open(out_root / "ytvis_train.json", "w") as f:
        json.dump({
            "info": ytvis.get("info", {}),
            "videos": dense_ytvis_videos,
            "annotations": dense_ytvis_anns,
            "categories": ytvis["categories"],
        }, f)
    # Also write COCO instance json pointing at the resized dense + orig images for Mask2Former training
    coco_images = []
    coco_anns = []
    img_id_counter = 1
    ann_id_counter = 1
    fname_to_cid = {}
    for dv in dense_ytvis_videos:
        for fn in dv["file_names"]:
            if fn not in fname_to_cid:
                if fn in orig_dims:
                    ih, iw = orig_dims[fn]
                else:
                    ih, iw = dv["height"], dv["width"]
                fname_to_cid[fn] = img_id_counter
                coco_images.append({"id": img_id_counter, "file_name": fn, "height": ih, "width": iw})
                img_id_counter += 1
    orig_by_fn = {}
    orig_id_to_fn = {im["id"]: im["file_name"] for im in orig_coco["images"]}
    for oa in orig_coco["annotations"]:
        orig_by_fn.setdefault(orig_id_to_fn[oa["image_id"]], []).append(oa)

    for fn, cid in fname_to_cid.items():
        if fn in orig_by_fn:
            for oa in orig_by_fn[fn]:
                coco_anns.append({**oa, "id": ann_id_counter, "image_id": cid})
                ann_id_counter += 1

    vmap = {dv["id"]: dv["file_names"] for dv in dense_ytvis_videos}
    for da in dense_ytvis_anns:
        fnames = vmap[da["video_id"]]
        for fn, seg, box, area in zip(fnames, da["segmentations"], da["bboxes"], da["areas"]):
            if not fn.startswith("sampled_frames/") and seg is not None:
                coco_anns.append({
                    "id": ann_id_counter,
                    "image_id": fname_to_cid[fn],
                    "category_id": 1,
                    "segmentation": seg,
                    "bbox": box,
                    "area": area,
                    "iscrowd": 0,
                })
                ann_id_counter += 1

    with open(out_root / "coco_train.json", "w") as f:
        json.dump({
            "info": orig_coco.get("info", {}),
            "licenses": orig_coco.get("licenses", []),
            "categories": orig_coco["categories"],
            "images": coco_images,
            "annotations": coco_anns,
        }, f)

    mean_cyc = float(np.mean(stats["mean_cycle_iou"])) if stats["mean_cycle_iou"] else 1.0
    print(f"Finished {args.out_name}: total_train_imgs={len(dense_train_lines)}, added_frames={stats['added_frames']}, added_masks={stats['added_masks']}, mean_cycle_iou={mean_cyc:.4f}, fallbacks={stats['fallbacks']}")


if __name__ == "__main__":
    main()
