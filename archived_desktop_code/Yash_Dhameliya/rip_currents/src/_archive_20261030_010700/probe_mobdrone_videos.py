"""Sample a few official MOBDrone training clips without storing the ZIP.

Only temporary video files and review frames are produced.  This does not
approve anything for model training; retained frames require visual audit.
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
import zipfile
from pathlib import Path

import cv2
import fsspec
from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
URL = "https://zenodo.org/records/5996890/files/MOBDrone_videos.zip"
DEFAULT_VIDEOS = (
    "video_split_fullhd/DJI_0915_0030_20m_1.mp4",
    "video_split_fullhd/DJI_0915_0020_30m.mp4",
    "video_split_fullhd/DJI_0915_0001_40m.mp4",
)


def sample_video(path: Path, label: str, destination: Path) -> list[dict]:
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise RuntimeError(f"cannot decode {label}")
    fps = capture.get(cv2.CAP_PROP_FPS)
    total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    if fps <= 0 or total <= 0:
        raise RuntimeError(f"invalid video metadata for {label}")
    duration = total / fps
    rows = []
    for second in range(0, min(int(duration), 121), 5):
        frame_number = min(int(second * fps), total - 1)
        capture.set(cv2.CAP_PROP_POS_FRAMES, frame_number)
        ok, frame = capture.read()
        if not ok:
            continue
        name = f"{Path(label).stem}_t{second:03d}.jpg"
        target = destination / name
        if not cv2.imwrite(str(target), frame, [cv2.IMWRITE_JPEG_QUALITY, 93]):
            raise RuntimeError(f"cannot write {target}")
        rows.append({"video": label, "frame": frame_number, "second": second,
                     "fps": fps, "duration_seconds": duration, "path": str(target)})
    capture.release()
    return rows


def write_sheets(rows: list[dict], output: Path) -> None:
    for start in range(0, len(rows), 12):
        page = Image.new("RGB", (1440, 1236), "white")
        draw = ImageDraw.Draw(page)
        for slot, item in enumerate(rows[start:start + 12]):
            with Image.open(item["path"]) as opened:
                thumb = opened.convert("RGB")
            thumb.thumbnail((470, 260))
            x = slot % 3 * 480 + (480 - thumb.width) // 2
            y = slot // 3 * 309
            page.paste(thumb, (x, y))
            draw.text((slot % 3 * 480 + 8, y + 260),
                      f"{Path(item['video']).stem} t={item['second']}s", fill="black")
        page.save(output / f"sheet_{start // 12:02d}.jpg", quality=91)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--video", action="append", dest="videos")
    args = parser.parse_args()
    output = args.output
    videos = tuple(args.videos or DEFAULT_VIDEOS)
    if output.exists():
        raise FileExistsError(f"refusing to overwrite {output}")
    frames_dir = output / "probe_frames"
    frames_dir.mkdir(parents=True)
    rows = []
    with fsspec.open(URL, "rb", block_size=16 * 1024 * 1024) as remote:
        with zipfile.ZipFile(remote) as archive:
            for video in videos:
                print(f"[download] {video}", flush=True)
                with tempfile.TemporaryDirectory(prefix="mobdrone_video_") as temp_dir:
                    local_video = Path(temp_dir) / Path(video).name
                    with archive.open(video) as source, local_video.open("wb") as target:
                        shutil.copyfileobj(source, target, length=8 * 1024 * 1024)
                    rows.extend(sample_video(local_video, video, frames_dir))
                print(f"[sampled] {video}: {len([r for r in rows if r['video'] == video])}", flush=True)
    write_sheets(rows, output)
    (output / "manifest.json").write_text(json.dumps({
        "source": URL,
        "license": "Creative Commons Attribution (see official MOBDrone page)",
        "policy": "Review only; no frame is approved or copied into training by this sampler",
        "items": rows,
    }, indent=2) + "\n")
    print(f"[done] {len(rows)} review frames: {output}", flush=True)


if __name__ == "__main__":
    main()
