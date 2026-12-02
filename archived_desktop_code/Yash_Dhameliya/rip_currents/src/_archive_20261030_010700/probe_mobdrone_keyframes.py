"""Inspect a few annotated large swimmers from one official MOBDrone clip."""

from __future__ import annotations

import json
import shutil
import tempfile
import zipfile
from pathlib import Path

import cv2
import fsspec
from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dataset_audits" / "mobdrone_large_subject_probe_20261022"
ANNOTATIONS = Path("/tmp/mobdrone_person_annotations_20261022.json")
URL = "https://zenodo.org/records/5996890/files/MOBDrone_videos.zip"
VIDEO = "video_split_fullhd/DJI_0804_0003_10m.mp4"
FRAMES = (44, 48, 52, 87, 90)


def main() -> None:
    if OUT.exists():
        raise FileExistsError(f"refusing to overwrite {OUT}")
    annotations = json.loads(ANNOTATIONS.read_text())
    names = {image["id"]: image["file_name"] for image in annotations["images"]}
    prefix = Path(VIDEO).stem
    boxes = {}
    for item in annotations["annotations"]:
        name = names[item["image_id"]]
        if name.startswith(prefix + "_"):
            frame_index = int(name.rsplit("_", 1)[1].split(".")[0])
            if frame_index in FRAMES:
                current = boxes.get(frame_index)
                if current is None or item["area"] > current["area"]:
                    boxes[frame_index] = item
    if len(boxes) != len(FRAMES):
        raise ValueError(f"missing annotations for {set(FRAMES) - boxes.keys()}")

    OUT.mkdir(parents=True)
    records = []
    with fsspec.open(URL, "rb", block_size=16 * 1024 * 1024) as remote:
        with zipfile.ZipFile(remote) as archive:
            with tempfile.TemporaryDirectory(prefix="mobdrone_keyframes_") as temp:
                video_path = Path(temp) / Path(VIDEO).name
                with archive.open(VIDEO) as source, video_path.open("wb") as target:
                    shutil.copyfileobj(source, target, length=8 * 1024 * 1024)
                capture = cv2.VideoCapture(str(video_path))
                if not capture.isOpened():
                    raise RuntimeError("cannot decode video")
                for frame_index in FRAMES:
                    capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
                    ok, bgr = capture.read()
                    if not ok:
                        raise RuntimeError(f"cannot decode frame {frame_index}")
                    height, width = bgr.shape[:2]
                    x, y, w, h = boxes[frame_index]["bbox"]
                    pad_x, pad_y = max(40, w * 0.65), max(40, h * 1.2)
                    left, top = max(0, int(x - pad_x)), max(0, int(y - pad_y))
                    right, bottom = min(width, int(x + w + pad_x)), min(height, int(y + h + pad_y))
                    crop = bgr[top:bottom, left:right]
                    name = f"{prefix}_frame_{frame_index:06d}.jpg"
                    target = OUT / name
                    cv2.imwrite(str(target), crop, [cv2.IMWRITE_JPEG_QUALITY, 95])
                    records.append({"video": VIDEO, "frame": frame_index, "bbox": boxes[frame_index]["bbox"],
                                    "crop": str(target), "crop_box": [left, top, right, bottom],
                                    "approved_for_training": False})
                capture.release()
    page = Image.new("RGB", (1200, 900), "white")
    draw = ImageDraw.Draw(page)
    for index, item in enumerate(records):
        with Image.open(item["crop"]) as opened:
            thumb = opened.convert("RGB")
        thumb.thumbnail((570, 250))
        x = index % 2 * 600 + (600 - thumb.width) // 2
        y = index // 2 * 300
        page.paste(thumb, (x, y))
        draw.text((index % 2 * 600 + 8, y + 255),
                  f"frame {item['frame']} box={tuple(round(v) for v in item['bbox'])}", fill="black")
    page.save(OUT / "contact_sheet.jpg", quality=92)
    (OUT / "manifest.json").write_text(json.dumps({
        "source": URL,
        "video": VIDEO,
        "policy": "review only; no training approval from box size alone",
        "items": records,
    }, indent=2) + "\n")
    print(f"[done] {len(records)} native-resolution subject crops saved in {OUT}")


if __name__ == "__main__":
    main()
