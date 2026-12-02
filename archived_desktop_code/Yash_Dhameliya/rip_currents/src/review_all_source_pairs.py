"""Make readable contact sheets for reviewing image, mask, and detections."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--per-sheet", type=int, default=36)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    args.output.mkdir(parents=True)
    items = json.loads(args.manifest.read_text())["items"]
    evidence = {row["filename"]: row for row in json.loads(args.evidence.read_text())}
    tile = 320
    cols = 6
    rows = (args.per_sheet + cols - 1) // cols
    for start in range(0, len(items), args.per_sheet):
        sheet = np.full((rows * tile, cols * tile, 3), 230, np.uint8)
        for slot, item in enumerate(items[start:start + args.per_sheet]):
            img = cv2.imread(item["path"])
            mask = cv2.imread(item["mask_path"], cv2.IMREAD_GRAYSCALE)
            if img is None or mask is None:
                raise FileNotFoundError(item["path"])
            img = cv2.resize(img, (tile, tile), interpolation=cv2.INTER_AREA)
            mask = cv2.resize(mask, (tile, tile), interpolation=cv2.INTER_NEAREST)
            # Show the inpainting region without obscuring the source anatomy.
            marked = img.copy()
            marked[mask > 127] = (0.87 * marked[mask > 127] +
                                  0.13 * np.array([0, 0, 255])).astype(np.uint8)
            edge = cv2.Canny(mask, 100, 200)
            marked[edge > 0] = (0, 0, 255)
            row = evidence.get(item["filename"], {})
            for label, score, box in row.get("detections", []):
                if label != "person" or score < 0.25:
                    continue
                x0, y0, x1, y1 = [int(round(v * tile / 1024)) for v in box]
                cv2.rectangle(marked, (x0, y0), (x1, y1), (0, 255, 0), 2)
            cv2.rectangle(marked, (0, 0), (tile, 27), (0, 0, 0), -1)
            title = f"{item['filename']} {item.get('pose', 'unlabeled')}"
            cv2.putText(marked, title[:37], (5, 19), cv2.FONT_HERSHEY_SIMPLEX,
                        0.52, (255, 255, 255), 1, cv2.LINE_AA)
            y, x = divmod(slot, cols)
            sheet[y * tile:(y + 1) * tile, x * tile:(x + 1) * tile] = marked
        cv2.imwrite(str(args.output / f"sheet_{start // args.per_sheet:02d}.jpg"),
                    sheet, [cv2.IMWRITE_JPEG_QUALITY, 86])
    print(f"{len(items)} pairs in {(len(items) + args.per_sheet - 1) // args.per_sheet} sheets")


if __name__ == "__main__":
    main()
