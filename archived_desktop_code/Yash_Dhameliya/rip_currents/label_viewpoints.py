"""Label each training photo as an overhead (drone) view or a ground-level view.

Why: many Desktop photos show people standing or floating, photographed from a
beach or boat. Captioned the same as drone photos, they teach the model to paint
upright, fully visible bodies ("arms up" poses) instead of submerged swimmers.

Step 1 - automatic guess + review sheets:
    python3 label_viewpoints.py
  Guess: a person whose head is clearly above their feet in the photo
  (head->feet pointing down, within +-35 degrees) is a ground-level shot; any
  other direction is overhead. Writes viewpoints.json and numbered contact
  sheets in viewpoint_review/ (green = overhead, red = ground-level).

Step 2 - fix wrong guesses by their sheet numbers, then check again:
    python3 label_viewpoints.py --ground 3 17 42 --overhead 5 9

Step 3 - rebuild with the labels (see run_pipeline.sh):
    VIEWPOINTS=viewpoints.json ./run_pipeline.sh build
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

HERE = Path(__file__).resolve().parent
OVERHEAD = "nadir drone photo"
GROUND = "photo"
UPRIGHT_TOLERANCE = 35.0     # degrees around "head straight above feet"


def newest_manifest() -> Path:
    candidates = sorted((HERE / "dataset_sources").glob("desktop277_canvases_*/manifest.json"),
                        key=lambda path: path.stat().st_mtime)
    if not candidates:
        raise SystemExit("No dataset found; run ./run_pipeline.sh build first.")
    return candidates[-1]


def thumbnail(path: str, label: str, number: int, size: int = 220) -> np.ndarray:
    with Image.open(path) as opened:
        rgb = np.asarray(ImageOps.exif_transpose(opened).convert("RGB"))
    image = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    scale = size / max(image.shape[:2])
    image = cv2.resize(image, (max(1, round(image.shape[1] * scale)),
                               max(1, round(image.shape[0] * scale))), interpolation=cv2.INTER_AREA)
    tile = np.full((size + 30, size, 3), 25, np.uint8)
    y, x = (size - image.shape[0]) // 2, (size - image.shape[1]) // 2
    tile[y:y + image.shape[0], x:x + image.shape[1]] = image
    colour = (60, 200, 60) if label == OVERHEAD else (60, 60, 230)
    cv2.rectangle(tile, (0, 0), (size - 1, size - 1), colour, 5)
    text = f"{number}  {'overhead' if label == OVERHEAD else 'GROUND'}"
    cv2.putText(tile, text, (6, size + 21), cv2.FONT_HERSHEY_SIMPLEX, .6, colour, 2, cv2.LINE_AA)
    return tile


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, default=None,
                        help="dataset manifest (default: the newest build)")
    parser.add_argument("--ground", type=int, nargs="*", default=[],
                        help="sheet numbers to mark as ground-level")
    parser.add_argument("--overhead", type=int, nargs="*", default=[],
                        help="sheet numbers to mark as overhead")
    parser.add_argument("--output", type=Path, default=HERE / "viewpoints.json")
    args = parser.parse_args()

    manifest = args.manifest or newest_manifest()
    photos = {}
    for item in json.loads(manifest.read_text())["items"]:
        photos.setdefault(item["source_path"], item.get("body_angle_deg"))
    order = sorted(photos)                       # stable numbering across runs

    labels = json.loads(args.output.read_text()) if args.output.exists() else {}
    for path in order:
        name = Path(path).name
        if name not in labels:
            angle = photos[path]
            upright = angle is not None and abs(angle - 90.0) <= UPRIGHT_TOLERANCE
            labels[name] = GROUND if upright else OVERHEAD
    for numbers, label in ((args.ground, GROUND), (args.overhead, OVERHEAD)):
        for number in numbers:
            if not 0 <= number < len(order):
                raise SystemExit(f"sheet number {number} is out of range 0-{len(order) - 1}")
            labels[Path(order[number]).name] = label
    args.output.write_text(json.dumps(labels, indent=2) + "\n")

    review = HERE / "viewpoint_review"
    review.mkdir(exist_ok=True)
    for old in review.glob("sheet_*.jpg"):
        old.unlink()
    tiles = [thumbnail(path, labels[Path(path).name], number) for number, path in enumerate(order)]
    per_page, columns = 48, 8
    for page in range(0, len(tiles), per_page):
        chunk = tiles[page:page + per_page]
        chunk += [np.zeros_like(tiles[0])] * ((-len(chunk)) % columns)
        sheet = np.vstack([np.hstack(chunk[i:i + columns]) for i in range(0, len(chunk), columns)])
        cv2.imwrite(str(review / f"sheet_{page // per_page:02d}.jpg"), sheet,
                    [cv2.IMWRITE_JPEG_QUALITY, 88])

    counts = {label: sum(labels[Path(p).name] == label for p in order) for label in (OVERHEAD, GROUND)}
    print(f"{len(order)} photos from {manifest.parent.name}: "
          f"{counts[OVERHEAD]} overhead, {counts[GROUND]} ground-level")
    print(f"Labels: {args.output}")
    print(f"Review: {review}/sheet_*.jpg  (fix with --ground N ... / --overhead N ...)")


if __name__ == "__main__":
    main()