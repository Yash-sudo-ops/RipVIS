#!/usr/bin/env python3
"""Train Ultralytics segmentation baseline on RipBench (5fps or dense train.txt)."""
import argparse
import os
import pathlib

os.environ.setdefault("YOLO_CONFIG_DIR", "/tmp/Ultralytics")
os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")

from ultralytics import YOLO

DATA_ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "ripbench"
RUNS_DIR = pathlib.Path(__file__).resolve().parent.parent / "runs"


def build_yolo_view(train_txt, val_txt, labels_dir, view_dir, img_root=None):
    view = pathlib.Path(view_dir)
    view.mkdir(parents=True, exist_ok=True)
    img_link = view / "images"
    lbl_link = view / "labels"
    if img_link.is_symlink() or img_link.exists():
        img_link.unlink()
    if lbl_link.is_symlink() or lbl_link.exists():
        lbl_link.unlink()
    img_link.symlink_to(pathlib.Path(img_root) if img_root else (DATA_ROOT / "images"))
    lbl_link.symlink_to(labels_dir)

    def _rewrite_manifest(src, dst):
        lines = pathlib.Path(src).read_text().splitlines()
        out = [f"{view}/{ln.lstrip('./')}" for ln in lines if ln.strip()]
        dst.write_text("\n".join(out) + "\n")
        return str(dst)

    tr_local = _rewrite_manifest(train_txt, view / "train.txt")
    va_local = _rewrite_manifest(val_txt, view / "val.txt")
    yaml_path = view / "data.yaml"
    yaml_path.write_text(
        f"path: {view}\ntrain: {tr_local}\nval: {va_local}\nnames:\n  0: rip_current\n"
    )
    return str(yaml_path)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--weights", default="yolo11n-seg.pt")
    p.add_argument("--name", default="yolo11n_seg_5fps")
    p.add_argument("--epochs", type=int, default=12)
    p.add_argument("--imgsz", type=int, default=640)
    p.add_argument("--batch", type=int, default=16)
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--train-txt", default=str(DATA_ROOT / "labels/instance_segmentation/yolo26/train.txt"))
    p.add_argument("--val-txt", default=str(DATA_ROOT / "labels/instance_segmentation/yolo26/val.txt"))
    p.add_argument("--labels-dir", default=str(DATA_ROOT / "labels/instance_segmentation/yolo26/labels"))
    p.add_argument("--img-root", default=None)
    p.add_argument("--view-dir", default="/tmp/ripbench_yolo_seg")
    p.add_argument("--cache", default="False")
    args = p.parse_args()

    yaml_path = build_yolo_view(args.train_txt, args.val_txt, pathlib.Path(args.labels_dir), args.view_dir, args.img_root)
    cache_val = False if args.cache.lower() == "false" else args.cache
    model = YOLO(args.weights)
    model.train(
        data=yaml_path,
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        workers=args.workers,
        project=str(RUNS_DIR),
        name=args.name,
        exist_ok=True,
        amp=True,
        cache=cache_val,
        val=True,
        plots=False,
        verbose=True,
    )


if __name__ == "__main__":
    main()
