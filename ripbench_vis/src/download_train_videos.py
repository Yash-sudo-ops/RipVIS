#!/usr/bin/env python3
"""Download only the 165 train-split raw MP4 videos from Irikos/RipBench."""
import csv
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "ripbench"
BASE = "https://huggingface.co/datasets/Irikos/RipBench/resolve/main"


def main():
    with open(ROOT / "video_metadata.csv") as f:
        train_rows = [r for r in csv.DictReader(f) if r["split"] == "train"]
    print(f"Downloading {len(train_rows)} train videos...")
    for i, r in enumerate(train_rows, 1):
        vid = r["video_id"]
        cls_dir = r["class"]  # rips | no-rips
        rel = f"videos/{cls_dir}/{vid}.mp4"
        dst = ROOT / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and dst.stat().st_size > 10000:
            continue
        url = f"{BASE}/{rel}"
        print(f"[{i}/{len(train_rows)}] {rel}", flush=True)
        subprocess.run(["curl", "-sSL", "-C", "-", "-f", url, "-o", str(dst)], check=True)
    print("All train videos downloaded.")


if __name__ == "__main__":
    main()
