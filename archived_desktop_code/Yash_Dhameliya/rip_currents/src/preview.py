"""Inspection previews in the same style as the dataset's previews/ folder:
full frame, green box around the swimmer, zoom inset in the top-left corner."""

import cv2
import numpy as np

GREEN, YELLOW = (0, 255, 0), (0, 255, 255)


def make_preview(frame: np.ndarray, bbox: tuple[int, int, int, int], caption: str) -> np.ndarray:
    H, W = frame.shape[:2]
    unit = max(1, W // 1920)                      # keep line widths and inset size resolution-independent
    x1, y1, x2, y2 = bbox
    out = frame.copy()

    side = int(max(x2 - x1, y2 - y1) * 3)
    cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
    x0, y0 = int(np.clip(cx - side // 2, 0, max(0, W - side))), int(np.clip(cy - side // 2, 0, max(0, H - side)))
    inset = cv2.resize(frame[y0:y0 + side, x0:x0 + side], (320 * unit,) * 2, interpolation=cv2.INTER_CUBIC)

    cv2.rectangle(out, (x1, y1), (x2, y2), GREEN, 2 * unit)
    pad = 20 * unit
    out[pad:pad + inset.shape[0], pad:pad + inset.shape[1]] = inset
    cv2.rectangle(out, (pad, pad), (pad + inset.shape[1], pad + inset.shape[0]), YELLOW, 2 * unit)
    cv2.putText(out, caption, (pad + 10 * unit, pad + 24 * unit), cv2.FONT_HERSHEY_SIMPLEX,
                0.55 * unit, YELLOW, unit + 1, cv2.LINE_AA)
    return out
