"""Person-shaped inpainting masks for the 277 Desktop swimmer photos.

Replaces the detector-rectangle masks of build_desktop277_pairs.py.  YOLO11
instance segmentation locates the visible person; from that silhouette this
writes, per photo:

    masks_tight/  visible person silhouette (also the label source at test time)
    masks_water/  silhouette plus a surrounding wake / refraction ring (the
                  inpaint mask used for training)
    previews/     contact sheets: tight = red, ring = blue

Nothing is synthesized and no photo is deleted or modified.  A photo with no
usable segmentation is flagged ``needs_review`` instead of being given a
full-frame fallback mask.  Segmentation is used only to build training masks.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps
from ultralytics import YOLO

from build_desktop277_pairs import AUDIT, AUDIT_GROUPS, EXTENSIONS, ROOT, SOURCE, caption

NONPERSON_MIN_CONF = 0.20  # any-class fallback below this is boxy / unreliable
MIN_CONF = 0.25          # below this the detection is flagged for review
MIN_FILL = 0.12          # silhouette area / its bbox area; lower = fragment
RING_FRACTION = 0.25     # wake ring width, fraction of the silhouette's long side
TIGHT_DILATE = 0.02      # cover the anti-aliased silhouette edge


def largest_component(mask: np.ndarray) -> np.ndarray:
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if count <= 1:
        return mask
    keep = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    return ((labels == keep) * 255).astype(np.uint8)


def person_silhouette(result, shape: tuple[int, int]):
    """Return (mask, confidence, n_instances, class_id) for the largest instance."""
    height, width = shape
    if result.masks is None or len(result.boxes) == 0:
        return None, 0.0, 0, -1
    best, best_area, best_conf, best_cls = None, 0, 0.0, -1
    for polygon, conf, cls in zip(result.masks.xy, result.boxes.conf.tolist(),
                                  result.boxes.cls.tolist()):
        if len(polygon) < 3:
            continue
        canvas = np.zeros((height, width), np.uint8)
        cv2.fillPoly(canvas, [np.round(polygon).astype(np.int32)], 255)
        area = int(np.count_nonzero(canvas))
        if area > best_area:
            best, best_area, best_conf, best_cls = canvas, area, float(conf), int(cls)
    if best is None:
        return None, 0.0, 0, -1
    return best, best_conf, len(result.boxes), best_cls


def build_masks(image: np.ndarray, silhouette: np.ndarray):
    """Crop around the silhouette and derive tight and water-ring masks."""
    height, width = image.shape[:2]
    ys, xs = np.where(silhouette > 0)
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    bw, bh = x1 - x0, y1 - y0
    long_side = max(bw, bh)
    pad_x, pad_y = max(32, round(bw * .6)), max(32, round(bh * .6))
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    cw, ch = min(width, bw + 2 * pad_x), min(height, bh + 2 * pad_y)
    left = max(0, min(width - cw, round(cx - cw / 2)))
    top = max(0, min(height - ch, round(cy - ch / 2)))
    crop = image[top:top + ch, left:left + cw]
    tight = silhouette[top:top + ch, left:left + cw].copy()
    tight = cv2.morphologyEx(tight, cv2.MORPH_CLOSE,
                             cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    grow = max(1, round(TIGHT_DILATE * long_side))
    tight = cv2.dilate(tight, cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (2 * grow + 1, 2 * grow + 1)))
    ring = max(3, round(RING_FRACTION * long_side))
    water = cv2.dilate(tight, cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (2 * ring + 1, 2 * ring + 1)))
    # Keep a thin unmasked context border so the inpaint always has real water.
    border = max(2, round(min(cw, ch) * .015))
    water[:border] = water[-border:] = 0
    water[:, :border] = water[:, -border:] = 0
    tight[water == 0] = 0
    return crop, tight, water, (x0, y0, x1, y1)


def review_flags(conf: float, n_persons: int, tight: np.ndarray, box, water: np.ndarray):
    flags = []
    if conf < MIN_CONF:
        flags.append("low_confidence")
    x0, y0, x1, y1 = box
    fill = np.count_nonzero(tight) / max(1, (x1 - x0) * (y1 - y0))
    if fill < MIN_FILL:
        flags.append("fragmentary_silhouette")
    if n_persons > 1:
        flags.append("multiple_persons")
    if water[:4].any() or water[-4:].any() or water[:, :4].any() or water[:, -4:].any():
        flags.append("ring_touches_crop_edge")
    return flags, fill


def tile_for(crop, tight, water, label, flagged):
    overlay = crop.astype(np.float32)
    ring_only = (water > 0) & (tight == 0)
    overlay[ring_only] = .6 * overlay[ring_only] + .4 * np.array([230, 90, 30], np.float32)
    overlay[tight > 0] = .45 * overlay[tight > 0] + .55 * np.array([40, 40, 230], np.float32)
    overlay = overlay.astype(np.uint8)
    scale = min(318 / overlay.shape[1], 218 / overlay.shape[0])
    overlay = cv2.resize(overlay, (max(1, round(overlay.shape[1] * scale)),
                                   max(1, round(overlay.shape[0] * scale))),
                         interpolation=cv2.INTER_AREA)
    tile = np.full((240, 320, 3), 235 if not flagged else 200, np.uint8)
    x, y = (320 - overlay.shape[1]) // 2, 2 + (218 - overlay.shape[0]) // 2
    tile[y:y + overlay.shape[0], x:x + overlay.shape[1]] = overlay
    cv2.putText(tile, label, (4, 234), cv2.FONT_HERSHEY_SIMPLEX, .38,
                (0, 0, 160) if flagged else (30, 30, 30), 1, cv2.LINE_AA)
    return tile


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--weights", type=Path, default=ROOT / "models/yolo11m-seg.pt")
    parser.add_argument("--device", default="0")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    files = sorted(p for p in SOURCE.iterdir()
                   if p.is_file() and p.suffix.lower() in EXTENSIONS)
    if len(files) != 277:
        raise ValueError(f"Expected 277 Desktop images; found {len(files)}")
    audit = {i["source_path"]: i for i in json.loads(AUDIT.read_text())["items"]}
    groups = {i["source_path"]: i for i in json.loads(AUDIT_GROUPS.read_text())["items"]}
    model = YOLO(str(args.weights))
    for part in ("images", "masks_tight", "masks_water", "previews"):
        (args.output / part).mkdir(parents=True)

    items, tiles = [], []
    for index, source in enumerate(files):
        with Image.open(source) as opened:
            rgb = np.asarray(ImageOps.exif_transpose(opened).convert("RGB"))
        image = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        result = model.predict(rgb, imgsz=1280, conf=.05, classes=[0],
                               device=args.device, verbose=False)[0]
        silhouette, conf, n_persons, cls = person_silhouette(result, image.shape[:2])
        class_name = "person"
        if silhouette is None or not np.any(silhouette):
            # A submerged swimmer is often segmented but labelled bird, dog, kite,
            # ...  Accept it as a silhouette only when confident, and flag it so
            # every such mask is checked by eye.
            # classes=None must be explicit: ultralytics reuses the previous call's
            # arguments, which would keep the person-only filter.
            result = model.predict(rgb, imgsz=1280, conf=.05, classes=None,
                                   device=args.device, verbose=False)[0]
            silhouette, conf, n_persons, cls = person_silhouette(result, image.shape[:2])
            class_name = model.names.get(cls, "unknown") if cls >= 0 else "none"
            if silhouette is not None and conf < NONPERSON_MIN_CONF:
                silhouette = None
        stem = f"person277_{index:03d}"
        annotation, old = audit.get(str(source), {}), groups.get(str(source), {})
        item = {
            "filename": f"{stem}.png", "source_path": str(source),
            "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "group": str(old.get("source_group") or f"desktop_{source.stem}"),
            "submersion_annotation": annotation.get("submersion"),
            "water_crosses_body": annotation.get("water_crosses_body"),
            "role": "desktop_real_photo", "caption": caption(annotation),
            "source_rights": "unverified", "segment_confidence": round(conf, 3),
            "n_persons_detected": n_persons, "segment_class": class_name,
        }
        if silhouette is None or not np.any(silhouette):
            item.update(status="needs_review", flags=["no_person_segmented"])
            items.append(item)
            blank = np.full((240, 320, 3), 200, np.uint8)
            cv2.putText(blank, f"{stem} NO PERSON FOUND", (4, 120),
                        cv2.FONT_HERSHEY_SIMPLEX, .45, (0, 0, 160), 1, cv2.LINE_AA)
            tiles.append(blank)
            continue
        crop, tight, water, box = build_masks(image, silhouette)
        flags, fill = review_flags(conf, n_persons, tight, box, water)
        if class_name != "person":
            flags.append(f"non_person_class:{class_name}")
        cv2.imwrite(str(args.output / "images" / item["filename"]), crop)
        cv2.imwrite(str(args.output / "masks_tight" / item["filename"]), tight)
        cv2.imwrite(str(args.output / "masks_water" / item["filename"]), water)
        long_side = max(box[2] - box[0], box[3] - box[1])
        item.update(
            status="needs_review" if flags else "auto_ok", flags=flags,
            path=str((args.output / "images" / item["filename"]).resolve()),
            mask_path=str((args.output / "masks_water" / item["filename"]).resolve()),
            tight_mask_path=str((args.output / "masks_tight" / item["filename"]).resolve()),
            width=crop.shape[1], height=crop.shape[0],
            person_width=box[2] - box[0], person_height=box[3] - box[1],
            silhouette_fill=round(fill, 3), long_side_px=long_side)
        items.append(item)
        label = f"{stem} c={conf:.2f} n={n_persons} fill={fill:.2f}" + (
            "  " + ",".join(flags) if flags else "")
        tiles.append(tile_for(crop, tight, water, label[:58], bool(flags)))
        if (index + 1) % 25 == 0:
            print(f"[masks] {index + 1}/277", flush=True)

    usable = [i for i in items if "mask_path" in i]
    desktop_groups = {i["group"] for i in usable}
    val_groups = {g for g in desktop_groups
                  if int(hashlib.sha256(g.encode()).hexdigest()[:8], 16) % 10 == 0}
    if len(val_groups) < 10:
        val_groups = set(sorted(desktop_groups)[:max(10, round(.1 * len(desktop_groups)))])
    for item in usable:
        item["split"] = "validation" if item["group"] in val_groups else "train"
    for offset in range(0, len(tiles), 20):
        page = tiles[offset:offset + 20]
        page += [np.zeros_like(page[0])] * ((-len(page)) % 4)
        sheet = np.vstack([np.hstack(page[i:i + 4]) for i in range(0, len(page), 4)])
        cv2.imwrite(str(args.output / "previews" / f"masks_{offset // 20:02d}.jpg"), sheet,
                    [cv2.IMWRITE_JPEG_QUALITY, 92])
    (args.output / "manifest.json").write_text(json.dumps({"items": items}, indent=2) + "\n")
    summary = {
        "photos": len(files), "usable": len(usable),
        "auto_ok": sum(i["status"] == "auto_ok" for i in items),
        "needs_review": sum(i["status"] == "needs_review" for i in items),
        "flags": dict(Counter(f for i in items for f in i["flags"])),
        "weights": str(args.weights),
    }
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
