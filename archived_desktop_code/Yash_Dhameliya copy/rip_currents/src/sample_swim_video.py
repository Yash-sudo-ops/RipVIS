"""Sample a swimming video uniformly and create an audit contact sheet."""

from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("video", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--samples", type=int, default=24)
    args = parser.parse_args()

    args.output.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(args.video))
    if not cap.isOpened():
        raise RuntimeError(f"cannot open {args.video}")
    count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = float(cap.get(cv2.CAP_PROP_FPS))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if count <= 0:
        raise RuntimeError("video reports no frames")

    tiles = []
    positions = np.linspace(0, count - 1, args.samples + 2, dtype=int)[1:-1]
    for index, frame_number in enumerate(positions):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_number))
        ok, frame = cap.read()
        if not ok:
            continue
        frame_path = args.output / f"frame_{index:03d}_{frame_number:08d}.jpg"
        cv2.imwrite(str(frame_path), frame, [cv2.IMWRITE_JPEG_QUALITY, 96])
        scale = min(360 / frame.shape[1], 205 / frame.shape[0])
        shown = cv2.resize(frame, (round(frame.shape[1] * scale), round(frame.shape[0] * scale)),
                           interpolation=cv2.INTER_AREA)
        tile = np.zeros((230, 360, 3), np.uint8)
        x = (360 - shown.shape[1]) // 2
        tile[:shown.shape[0], x:x + shown.shape[1]] = shown
        seconds = frame_number / max(fps, 1e-6)
        cv2.putText(tile, f"{seconds:.1f}s  frame {frame_number}", (8, 222),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 255, 255), 1, cv2.LINE_AA)
        tiles.append(tile)
    cap.release()
    if not tiles:
        raise RuntimeError("no sample frames decoded")
    columns = 4
    while len(tiles) % columns:
        tiles.append(np.zeros_like(tiles[0]))
    sheet = np.vstack([np.hstack(tiles[i:i + columns])
                       for i in range(0, len(tiles), columns)])
    cv2.imwrite(str(args.output / "contact_sheet.jpg"), sheet,
                [cv2.IMWRITE_JPEG_QUALITY, 95])
    print(f"video={width}x{height} fps={fps:.3f} frames={count} duration={count / fps:.1f}s")
    print(f"saved={len(positions)} samples to {args.output}")


if __name__ == "__main__":
    main()
