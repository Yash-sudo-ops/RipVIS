#!/usr/bin/env python3
"""Fine-tune Mask2Former (Swin-Tiny) on RipBench COCO instance annotations (for MinVIS/VIS)."""
import argparse
import json
import os
import pathlib
import time

os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")

import cv2
import numpy as np
import torch
from pycocotools import mask as mask_utils
from torch.utils.data import DataLoader, Dataset
from transformers import Mask2FormerForUniversalSegmentation, Mask2FormerImageProcessor

DATA_ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "ripbench"
CKPT_ROOT = pathlib.Path(__file__).resolve().parent.parent / "checkpoints"


class RipCocoDataset(Dataset):
    def __init__(self, json_path, img_root, img_size=512, max_samples=0):
        with open(json_path) as f:
            coco = json.load(f)
        self.img_root = pathlib.Path(img_root)
        self.img_size = img_size
        self.images = coco["images"][:max_samples] if max_samples > 0 else coco["images"]
        self.anns_by_img = {im["id"]: [] for im in self.images}
        for ann in coco["annotations"]:
            if ann["image_id"] in self.anns_by_img:
                self.anns_by_img[ann["image_id"]].append(ann)

    def __len__(self):
        return len(self.images)

    def __getitem__(self, idx):
        im = self.images[idx]
        img_bgr = cv2.imread(str(self.img_root / im["file_name"]))
        img = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
        h, w = im["height"], im["width"]
        img_rs = cv2.resize(img, (self.img_size, self.img_size), interpolation=cv2.INTER_LINEAR)
        anns = self.anns_by_img[im["id"]]
        masks = []
        for a in anns:
            seg = a["segmentation"]
            if isinstance(seg, dict):
                rle = seg if not isinstance(seg.get("counts"), list) else mask_utils.frPyObjects(seg, h, w)
                m = mask_utils.decode(rle)
                if m.shape[:2] != (self.img_size, self.img_size):
                    m = cv2.resize(m, (self.img_size, self.img_size), interpolation=cv2.INTER_NEAREST)
            else:
                sx, sy = self.img_size / float(w), self.img_size / float(h)
                scaled = [[v * (sx if i % 2 == 0 else sy) for i, v in enumerate(poly)] for poly in seg]
                rles = mask_utils.frPyObjects(scaled, self.img_size, self.img_size)
                rle = mask_utils.merge(rles) if isinstance(rles, list) else rles
                m = mask_utils.decode(rle)
            if m.any():
                masks.append(torch.from_numpy(m.astype(np.float32)))
        if masks:
            mask_tensor = torch.stack(masks, dim=0)
            cls_tensor = torch.zeros(len(masks), dtype=torch.long)
        else:
            mask_tensor = torch.zeros((0, self.img_size, self.img_size), dtype=torch.float32)
            cls_tensor = torch.zeros((0,), dtype=torch.long)
        return img_rs, mask_tensor, cls_tensor


def make_collate(processor):
    def collate(batch):
        imgs, mask_list, cls_list = zip(*batch)
        enc = processor(images=list(imgs), return_tensors="pt")
        enc["mask_labels"] = list(mask_list)
        enc["class_labels"] = list(cls_list)
        return enc
    return collate


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--backbone", default="facebook/mask2former-swin-tiny-coco-instance")
    p.add_argument("--train-json", default=str(DATA_ROOT / "labels/instance_segmentation/coco/train.json"))
    p.add_argument("--img-root", default=str(DATA_ROOT / "images"))
    p.add_argument("--out-dir", default=str(CKPT_ROOT / "mask2former_5fps"))
    p.add_argument("--img-size", type=int, default=512)
    p.add_argument("--batch-size", type=int, default=4)
    p.add_argument("--grad-accum", type=int, default=4)
    p.add_argument("--epochs", type=int, default=3)
    p.add_argument("--lr", type=float, default=1e-4)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--max-samples", type=int, default=0)
    args = p.parse_args()

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    processor = Mask2FormerImageProcessor(
        do_resize=False, do_rescale=True, do_normalize=True,
        image_mean=[0.485, 0.456, 0.406], image_std=[0.229, 0.224, 0.225],
    )
    model = Mask2FormerForUniversalSegmentation.from_pretrained(
        args.backbone,
        num_labels=1,
        id2label={0: "rip_current"},
        label2id={"rip_current": 0},
        ignore_mismatched_sizes=True,
    ).to(device)

    ds = RipCocoDataset(args.train_json, args.img_root, args.img_size, args.max_samples)
    dl = DataLoader(ds, batch_size=args.batch_size, shuffle=True, num_workers=args.workers,
                    pin_memory=True, collate_fn=make_collate(processor))

    # Differential LR: 0.1x for pretrained Swin backbone
    backbone_params, head_params = [], []
    for n, param in model.named_parameters():
        if not param.requires_grad:
            continue
        if "pixel_level_module.encoder" in n:
            backbone_params.append(param)
        else:
            head_params.append(param)
    opt = torch.optim.AdamW([
        {"params": backbone_params, "lr": args.lr * 0.1},
        {"params": head_params, "lr": args.lr},
    ], weight_decay=0.05)

    total_steps = max(1, (len(dl) // args.grad_accum) * args.epochs)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=total_steps, eta_min=1e-6)

    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    model.train()

    for ep in range(1, args.epochs + 1):
        running = 0.0
        t0 = time.time()
        opt.zero_grad(set_to_none=True)
        for step, batch in enumerate(dl, 1):
            pv = batch["pixel_values"].to(device, non_blocking=True)
            pm = batch["pixel_mask"].to(device, non_blocking=True)
            ml = [m.to(device, non_blocking=True) for m in batch["mask_labels"]]
            cl = [c.to(device, non_blocking=True) for c in batch["class_labels"]]
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=(device.type == "cuda")):
                out = model(pixel_values=pv, pixel_mask=pm, mask_labels=ml, class_labels=cl)
                loss = out.loss / args.grad_accum
            loss.backward()
            running += float(out.loss.item())
            if step % args.grad_accum == 0 or step == len(dl):
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                opt.step()
                opt.zero_grad(set_to_none=True)
                sched.step()
            if step == 1 or step % 25 == 0 or step == len(dl):
                dt = max(1e-3, time.time() - t0)
                eta_m = (dt / step) * (len(dl) - step) / 60.0
                print(f"[ep {ep}/{args.epochs}] step {step}/{len(dl)} avg_loss={running/step:.4f} eta={eta_m:.1f}m", flush=True)
            if step % 1500 == 0:
                latest_dir = out_dir / "latest"
                model.save_pretrained(latest_dir)
                processor.save_pretrained(latest_dir)
        ep_dir = out_dir / f"epoch_{ep}"
        model.save_pretrained(ep_dir)
        processor.save_pretrained(ep_dir)
        print(f"Saved checkpoint to {ep_dir}", flush=True)

    model.save_pretrained(out_dir / "final")
    processor.save_pretrained(out_dir / "final")


if __name__ == "__main__":
    main()
