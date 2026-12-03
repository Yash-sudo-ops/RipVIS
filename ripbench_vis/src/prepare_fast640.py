#!/usr/bin/env python3
"""Create a 640px max-side mirror of train/val sampled_frames for fast GPU training IO."""
import concurrent.futures
import pathlib
import cv2

DATA_ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "ripbench"
OUT_ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "fast640"


def _process_one(rel_path):
    rel = rel_path.lstrip("./")
    src = DATA_ROOT / rel
    dst = OUT_ROOT / rel
    if dst.exists():
        return 0
    dst.parent.mkdir(parents=True, exist_ok=True)
    img = cv2.imread(str(src))
    if img is None:
        return 0
    h, w = img.shape[:2]
    if max(h, w) > 640:
        scale = 640.0 / max(h, w)
        img = cv2.resize(img, (max(1, int(round(w * scale))), max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(dst), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return 1


def main():
    lines = []
    for sp in ("train.txt", "val.txt"):
        lines.extend((DATA_ROOT / "splits" / "s1.3" / sp).read_text().splitlines())
    lines = [ln for ln in lines if ln.strip() and "sampled_frames/" in ln]
    print(f"Preparing fast640 mirror for {len(lines)} frames...", flush=True)
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(_process_one, lines, chunksize=64):
            done += res
    print(f"Done. Wrote {done} images to {OUT_ROOT / 'images'}")


if __name__ == "__main__":
    main()
