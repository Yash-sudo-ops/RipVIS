"""Selectively download large SeaDronesSee swimmers from the HF v2 mirror.

The full mirror is intentionally not cloned. Metadata is scanned locally, one
strong frame is selected per short numeric sequence bucket, and only those
frames are downloaded. Crops retain generous surrounding water for judging
real surface interaction.
"""

from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path

import cv2


REPO_RAW = "https://huggingface.co/datasets/dronefreak/SeaDronesSee/resolve/main"


def candidates(metadata_dir: Path, minimum_side: int, bucket_size: int) -> list[dict]:
    best: dict[tuple[str, int], dict] = {}
    for metadata_path in sorted(metadata_dir.glob("*.jsonl")):
        split, shard = metadata_path.stem.split("_")
        for line in metadata_path.open():
            record = json.loads(line)
            swimmers = [box for box, category in zip(
                record["objects"]["bbox"], record["objects"]["categories"])
                        if category == 0]
            if not swimmers:
                continue
            box = max(swimmers, key=lambda value: max(value[2], value[3]))
            long_side = max(box[2], box[3])
            if long_side < minimum_side:
                continue
            frame_id = int(Path(record["file_name"]).stem)
            item = {
                "split": split,
                "shard": shard,
                "file_name": record["file_name"],
                "frame_id": frame_id,
                "bbox": box,
                "long_side": long_side,
                "swimmers_in_frame": len(swimmers),
            }
            key = (split, frame_id // bucket_size)
            # Prefer isolated subjects, then the largest available swimmer.
            score = (len(swimmers) == 1, long_side)
            old = best.get(key)
            old_score = ((old["swimmers_in_frame"] == 1), old["long_side"]) if old else None
            if old is None or score > old_score:
                best[key] = item
    return sorted(best.values(), key=lambda item: (item["split"], item["frame_id"]))


def download(url: str, destination: Path) -> None:
    if destination.is_file() and destination.stat().st_size > 0:
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "rip-currents-dataset-curator/1.0"})
    with urllib.request.urlopen(request, timeout=120) as response:
        destination.write_bytes(response.read())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--minimum-side", type=int, default=160)
    parser.add_argument("--bucket-size", type=int, default=10)
    parser.add_argument("--padding", type=float, default=0.65)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--single-only", action="store_true",
                        help="retain only frames containing one annotated swimmer")
    parser.add_argument("--sequence-groups", type=str, default="",
                        help="comma-separated split_NNN frame groups, e.g. train_53,val_34")
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        raise FileExistsError(f"refusing to overwrite non-empty output: {args.output}")
    frames_dir = args.output / "frames"
    crops_dir = args.output / "crops"
    frames_dir.mkdir(parents=True)
    crops_dir.mkdir(parents=True)

    selected = candidates(args.metadata, args.minimum_side, args.bucket_size)
    if args.single_only:
        selected = [item for item in selected if item["swimmers_in_frame"] == 1]
    if args.sequence_groups:
        allowed = {value.strip() for value in args.sequence_groups.split(",") if value.strip()}
        selected = [item for item in selected
                    if f"{item['split']}_{item['frame_id'] // 100}" in allowed]
    if args.limit:
        selected = selected[:args.limit]
    manifest = []
    for index, item in enumerate(selected, 1):
        remote = (f"data/images/{item['split']}/shard_{item['shard']}/"
                  f"{item['file_name']}")
        frame_name = f"{item['split']}_{item['shard']}_{item['file_name']}"
        frame_path = frames_dir / frame_name
        download(f"{REPO_RAW}/{remote}", frame_path)
        image = cv2.imread(str(frame_path))
        if image is None:
            print(f"[skip] unreadable {frame_path}", flush=True)
            continue
        height, width = image.shape[:2]
        x, y, box_width, box_height = map(int, item["bbox"])
        pad_x = round(box_width * args.padding)
        pad_y = round(box_height * args.padding)
        x1, y1 = max(0, x - pad_x), max(0, y - pad_y)
        x2, y2 = min(width, x + box_width + pad_x), min(height, y + box_height + pad_y)
        crop = image[y1:y2, x1:x2]
        crop_name = f"sds_{item['split']}_{item['shard']}_{Path(item['file_name']).stem}.jpg"
        crop_path = crops_dir / crop_name
        cv2.imwrite(str(crop_path), crop, [cv2.IMWRITE_JPEG_QUALITY, 97])
        manifest.append({
            "filename": crop_name,
            "crop_path": str(crop_path.resolve()),
            "source_image": str(frame_path.resolve()),
            "source_remote": remote,
            "source_frame_id": item["frame_id"],
            "source_group": f"{item['split']}_bucket_{item['frame_id'] // args.bucket_size}",
            "height": box_height,
            "width": box_width,
            "aspect_ratio": round(box_width / max(1, box_height), 4),
            "alt_m": 0.0,
            "pitch_deg": 0.0,
            "pose_state": "requires_visual_review",
            "swimmers_in_frame": item["swimmers_in_frame"],
        })
        print(f"[{index}/{len(selected)}] {crop_name} bbox={box_width}x{box_height}", flush=True)
    (crops_dir / "swimmer_manifest.json").write_text(json.dumps(manifest, indent=2))
    (args.output / "selection.json").write_text(json.dumps(selected, indent=2))
    print(f"[done] {len(manifest)} selective crops in {crops_dir}", flush=True)


if __name__ == "__main__":
    main()
