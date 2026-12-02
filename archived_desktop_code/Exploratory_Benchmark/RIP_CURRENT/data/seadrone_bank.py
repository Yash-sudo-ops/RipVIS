"""Audited SeaDronesSee crop bank with sequence splits and body masks."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple
import json

import cv2
import numpy as np

from config import config

SPLITS = config.PROJECT_ROOT / "config" / "seadronessee_splits.json"


class SeaDronesSeeDataError(RuntimeError):
    pass


def _load_json(path: Path) -> Any:
    if not path.is_file():
        raise SeaDronesSeeDataError(f"Required SeaDronesSee file is missing: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SeaDronesSeeDataError(f"Invalid JSON at {path}: {exc}") from exc


def _image_index() -> Dict[int, Dict[str, Any]]:
    result: Dict[int, Dict[str, Any]] = {}
    for split in ("train", "val"):
        data = _load_json(config.SEADRONE_ANNOTATIONS_DIR / f"instances_{split}.json")
        categories = {int(x["id"]): x["name"] for x in data["categories"]}
        if categories.get(1) != "swimmer":
            raise SeaDronesSeeDataError(f"Expected category 1=swimmer, got {categories}")
        for image in data["images"]:
            result[int(image["id"])] = image
    return result


def records(split: str = "train") -> List[Dict[str, Any]]:
    allowed = set(_load_json(SPLITS)[split])
    images = _image_index()
    rows = []
    missing = []
    for item in _load_json(config.SEADRONE_MANIFEST):
        if item.get("category") != "swimmer":
            continue
        path = config.SEADRONE_CROPS_DIR / item["crop"]
        if not path.is_file() or cv2.imread(str(path)) is None:
            missing.append(path.name)
            continue
        image = images.get(int(item["image_id"]))
        if image is None:
            raise SeaDronesSeeDataError(f"Unknown image_id {item['image_id']} for {path.name}")
        source = image.get("source") or {}
        sequence = source.get("video")
        if sequence in allowed:
            rows.append({**item, "crop_path": str(path), "source_sequence": sequence,
                         "frame_no": source.get("frame_no")})
    if not rows:
        raise SeaDronesSeeDataError(f"No valid swimmers for split={split}, sequences={sorted(allowed)}")
    return rows


def reviewed_body_mask(crop: np.ndarray, allow_compact: bool = False) -> Tuple[np.ndarray, Dict[str, float]]:
    """Pixel matte constrained by COCO crop geometry, then segmented by GrabCut.

    The context crop has roughly 10–12% padding around its COCO box. Pixels
    outside that box are definite water; pixels inside are classified rather
    than blindly treated as the person.
    """
    h, w = crop.shape[:2]
    if h < 20 or w < 20:
        raise SeaDronesSeeDataError("crop is too small for a body mask")
    mx, my = max(2, round(w * .11)), max(2, round(h * .11))
    lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB).astype(np.float32)
    border = np.concatenate((lab[:4].reshape(-1, 3), lab[-4:].reshape(-1, 3),
                             lab[:, :4].reshape(-1, 3), lab[:, -4:].reshape(-1, 3)))
    med, std = np.median(border, axis=0), np.std(border, axis=0) + 4.0
    distance = np.sqrt(np.sum(((lab - med) / std) ** 2, axis=2))
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    b, _, r = cv2.split(crop)
    likely = ((distance > 2.8) | (hsv[..., 2] < 48) |
              ((r.astype(np.int16) > b.astype(np.int16) + 14) & (r > 55)))
    likely[:my] = likely[h-my:] = False
    likely[:, :mx] = likely[:, w-mx:] = False
    mask = np.full((h, w), cv2.GC_BGD, np.uint8)
    mask[my:h-my, mx:w-mx] = cv2.GC_PR_BGD
    mask[likely] = cv2.GC_PR_FGD
    mask[likely & (distance > 4.2)] = cv2.GC_FGD
    try:
        cv2.grabCut(crop, mask, None, np.zeros((1, 65), np.float64),
                    np.zeros((1, 65), np.float64), 1, cv2.GC_INIT_WITH_MASK)
        body = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    except cv2.error as exc:
        raise SeaDronesSeeDataError(f"GrabCut failed: {exc}") from exc
    body = cv2.morphologyEx(body, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    body = cv2.morphologyEx(body, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(body)
    if count <= 1:
        raise SeaDronesSeeDataError("empty body mask")
    largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    body = (labels == largest).astype(np.uint8) * 255
    contours, _ = cv2.findContours(body, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    (_, _), (rw, rh), angle = cv2.minAreaRect(max(contours, key=cv2.contourArea))
    elongation = max(rw, rh) / max(1.0, min(rw, rh))
    fraction = float((body > 0).mean())
    border_touch = bool(np.any(body[[0, -1], :]) or np.any(body[:, [0, -1]]))
    metrics = {"body_fraction": fraction, "elongation": float(elongation),
               "angle_deg": float(angle), "border_touch": float(border_touch)}
    minimum_elongation = 1.0 if allow_compact else 1.6
    if border_touch or not (0.025 <= fraction <= 0.40) or not (minimum_elongation <= elongation <= 7.0):
        raise SeaDronesSeeDataError(f"body mask rejected: {metrics}")
    return body, metrics


def reviewed_records(split: str = "train") -> List[Dict[str, Any]]:
    accepted = []
    for row in records(split):
        crop = cv2.imread(row["crop_path"])
        try:
            mask, metrics = reviewed_body_mask(crop)
        except SeaDronesSeeDataError:
            continue
        accepted.append({**row, "mask": mask, "mask_metrics": metrics})
    if not accepted:
        raise SeaDronesSeeDataError(f"No reviewed masks passed for {split}")
    return accepted


def audit() -> Dict[str, Any]:
    split_rows = {name: records(name) for name in ("train", "validation", "test")}
    sequences = {name: sorted({x["source_sequence"] for x in rows}) for name, rows in split_rows.items()}
    names = list(sequences)
    for i, left in enumerate(names):
        for right in names[i+1:]:
            overlap = set(sequences[left]) & set(sequences[right])
            if overlap:
                raise SeaDronesSeeDataError(f"Sequence leakage {left}/{right}: {sorted(overlap)}")
    reviewed = {name: len(reviewed_records(name)) for name in ("train", "validation", "test")}
    backgrounds = sorted(p for d in config.RIPVIS_DATASET_DIR.glob("video_*_frames") for p in d.glob("*.jpg"))
    if not backgrounds:
        raise SeaDronesSeeDataError(f"No RipVIS frames under {config.RIPVIS_DATASET_DIR}")
    result = {"source": "SeaDronesSee", "target_backgrounds": "RipVIS",
              "counts": {**{k: len(v) for k, v in split_rows.items()}, "ripvis": len(backgrounds)},
              "reviewed_masks": reviewed, "sequences": sequences}
    print(json.dumps(result, indent=2))
    return result
