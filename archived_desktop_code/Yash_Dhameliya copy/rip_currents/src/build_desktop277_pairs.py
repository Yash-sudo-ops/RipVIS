"""Make an isolated SDXL inpainting dataset from all 277 Desktop photos.

The original photographs are targets; no swimmer or water pixels are
synthesized. Each training canvas is made the way sdxl_native_inpaint_smoke.py
makes a RipVIS canvas, using the same shared helpers:

* a square window with the swimmer at Config.occupancy of its side,
* reduced to drone resolution (swimmer 75-100 px long) and JPEG re-encoded,
  then cubic-upscaled to 1024 px, so texture matches an upscaled RipVIS window,
* the generator's broad ellipse + wake-tail edit region, with its long axis on
  the real body and the tail toward the feet,
* one caption per photo in the generator's prompt template.

Earlier versions cropped at native resolution (tiny canvases that training
then reflect-padded, mirroring limbs), used axis-aligned rectangle masks,
accepted 0.06-confidence detections, masked the whole frame when no person
was found, and captioned every photo "Real photograph of a person ...".
Photos that cannot be made to match are now skipped, with the reason recorded
in summary.json.

Detection is only used to place the training mask; generation uses no detector.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps
from ultralytics import YOLO

from sdxl_native_inpaint_smoke import (ATTIRE_LIFE_JACKET, ATTIRE_SWIMWEAR, DRONE_LENGTH_RANGE,
                                       GEN_SIZE, body_axis, broad_edit_region, caption,
                                       drone_scale_canvas, life_jacket_fraction)


ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path('/home/cvl_project_ss26_dumitriu/Desktop/training dataset/training dataset 1')
AUDIT = ROOT / 'dataset_audits/desktop_submersion_annotations_20261026_v5/manifest.json'
AUDIT_GROUPS = ROOT / 'dataset_audits/desktop_submersion_annotations_20261026_v4/manifest.json'
EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.avif'}

PERSON_CONF = 0.10          # 0.25 missed 72 partly submerged swimmers; 0.06 admitted noise
OTHER_PERSON_CONF = 0.25    # the swimmer itself is chosen among boxes at least this confident
DUPLICATE_OVERLAP = 0.4     # a box this much inside the swimmer's box is the same person
DETECT_SIZE = 1280         # 640 px made small swimmers in large photos disappear
KEYPOINT_CONF = 0.30
LIFE_JACKET_FRACTION = 0.06
MAX_CENTER_OFFSET = 0.08    # generation centres lie within 0.48-0.52 of the canvas
# If spread limbs leave the mask, show the swimmer smaller in the same window
# geometry instead of changing the mask shape the generator uses.
ZOOM_OUT_STEPS = (1.0, 1.12, 1.25, 1.4)
VALIDATION_FRACTION = 0.12


def overlap_of(box, reference) -> float:
    """Share of ``box``'s area that lies inside ``reference``."""
    width = max(0.0, min(box[2], reference[2]) - max(box[0], reference[0]))
    height = max(0.0, min(box[3], reference[3]) - max(box[1], reference[1]))
    area = max(1e-6, (box[2] - box[0]) * (box[3] - box[1]))
    return float(width * height / area)


def overlaps_mask(box, mask: np.ndarray, x0: float, y0: float, scale: float) -> bool:
    """Does another person's box (photo coordinates) touch the edit mask?"""
    height, width = mask.shape
    bx0 = int(np.clip((box[0] - x0) * scale, 0, width))
    by0 = int(np.clip((box[1] - y0) * scale, 0, height))
    bx1 = int(np.clip((box[2] - x0) * scale, 0, width))
    by1 = int(np.clip((box[3] - y0) * scale, 0, height))
    return bx1 > bx0 and by1 > by0 and bool(mask[by0:by1, bx0:bx1].any())


def mask_covers(mask: np.ndarray, points, margin: int) -> bool:
    """Every confident keypoint must lie inside the mask with some margin to spare."""
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * margin + 1, 2 * margin + 1))
    inner = cv2.erode(mask, kernel)
    height, width = mask.shape
    for x, y in points:
        xi, yi = int(round(x)), int(round(y))
        if not (0 <= xi < width and 0 <= yi < height) or inner[yi, xi] == 0:
            return False
    return True


def preview_tile(canvas: np.ndarray, mask: np.ndarray, record: dict, label: str) -> np.ndarray:
    """Canvas | masked conditioning | mask overlay with a head->feet arrow."""
    masked = canvas.copy()
    masked[mask > 0] = 0
    overlay = canvas.copy()
    overlay[mask > 0] = (0.4 * overlay[mask > 0] + 0.6 * np.array([40, 40, 230])).astype(np.uint8)
    cx, cy = record['center']
    radians = math.radians(record['angle_deg'])
    tip = (int(cx + 0.3 * GEN_SIZE * math.cos(radians)), int(cy + 0.3 * GEN_SIZE * math.sin(radians)))
    cv2.arrowedLine(overlay, (int(cx), int(cy)), tip, (0, 255, 255), 8, tipLength=0.15)
    tile = np.hstack([cv2.resize(image, (256, 256), interpolation=cv2.INTER_AREA)
                      for image in (canvas, masked, overlay)])
    cv2.putText(tile, label[:90], (4, 248), cv2.FONT_HERSHEY_SIMPLEX, .38,
                (0, 255, 255), 1, cv2.LINE_AA)
    return tile


def load_json(path: Path | None) -> dict:
    return json.loads(path.read_text()) if path else {}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--variants', type=int, default=2,
                        help='canvases per photo, each with its own drone scale and mask draw')
    parser.add_argument('--viewpoints', type=Path, default=None,
                        help='JSON {source file name: "nadir drone photo" | "oblique aerial photo" | "photo"}')
    parser.add_argument('--attire-overrides', type=Path, default=None,
                        help=f'JSON {{source file name: "{ATTIRE_LIFE_JACKET}" | "{ATTIRE_SWIMWEAR}"}}')
    parser.add_argument('--default-view', default='photo',
                        help='caption view label for photos missing from --viewpoints')
    parser.add_argument('--max-pad-fraction', type=float, default=0.75,
                        help='largest share of a close-up window that may be water padding')
    parser.add_argument('--only-partial', action='store_true',
                        help='keep only photos annotated as partly submerged, so every '
                             'training target shows the lower body under water')
    parser.add_argument('--only-view', default=None,
                        help='keep only photos with this --viewpoints label, '
                             'e.g. "nadir drone photo" to drop ground-level shots')
    parser.add_argument('--drone-length', type=float, nargs=2, default=list(DRONE_LENGTH_RANGE),
                        metavar=('MIN', 'MAX'),
                        help='swimmer length in drone pixels; centre it on the generator\'s '
                             '--swimmer-length (run_pipeline.sh does this automatically)')
    parser.add_argument('--jpeg-quality', type=int, nargs=2, default=[90, 98],
                        metavar=('MIN', 'MAX'),
                        help='JPEG re-encoding range; the old 80-95 taught blocky, degraded swimmers')
    parser.add_argument('--seed', type=int, default=3107)
    parser.add_argument('--device', default='cpu')
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    if not 0 < args.drone_length[0] <= args.drone_length[1]:
        parser.error('--drone-length needs 0 < MIN <= MAX')
    if not 1 <= args.jpeg_quality[0] <= args.jpeg_quality[1] <= 100:
        parser.error('--jpeg-quality needs 1 <= MIN <= MAX <= 100')
    files = sorted(p for p in SOURCE.iterdir() if p.is_file() and p.suffix.lower() in EXTENSIONS)
    if len(files) != 277:
        raise ValueError(f'Expected 277 Desktop images; found {len(files)}')
    audit = {item['source_path']: item for item in json.loads(AUDIT.read_text())['items']}
    groups = {item['source_path']: item for item in json.loads(AUDIT_GROUPS.read_text())['items']}
    views, attire_overrides = load_json(args.viewpoints), load_json(args.attire_overrides)
    model = YOLO(str(ROOT / 'models/yolo11m-pose.pt'))
    for part in ('images', 'masks', 'previews'):
        (args.output / part).mkdir(parents=True, exist_ok=True)

    rng = np.random.default_rng(args.seed)
    items, skipped, tiles = [], Counter(), []
    for index, source in enumerate(files):
        if args.only_partial and audit.get(str(source), {}).get('submersion') != 'partial':
            skipped['not_annotated_partial'] += 1
            continue
        if args.only_view and views.get(source.name, args.default_view) != args.only_view:
            skipped['other_viewpoint'] += 1
            continue
        with Image.open(source) as opened:
            rgb = np.asarray(ImageOps.exif_transpose(opened).convert('RGB'))
        image = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        result = model.predict(rgb, imgsz=DETECT_SIZE, device=args.device, conf=PERSON_CONF,
                               verbose=False)[0]
        if result.boxes is None or len(result.boxes) == 0 or result.keypoints is None:
            skipped['no_confident_person'] += 1
            continue
        boxes = result.boxes.xyxy.cpu().numpy()
        confidences = result.boxes.conf.cpu().numpy()
        areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
        # The swimmer is the largest confident box; low-confidence boxes are
        # only used when nothing confident was found.
        confident = confidences >= OTHER_PERSON_CONF
        best = int(np.where(confident, areas, -1).argmax()) if confident.any() else int(areas.argmax())
        # Low-confidence boxes and boxes lying mostly on the chosen swimmer are
        # duplicate detections of that same person (e.g. an upper-body box),
        # not a second swimmer; ignore them in the other-person check.
        # Every other detection counts, even a weak one: a second swimmer inside
        # the mask taught the model to paint two people. Duplicates are already
        # removed by the overlap rule, which was what the 0.25 cut-off was for.
        others = [i for i in range(len(boxes)) if i != best
                  and overlap_of(boxes[i], boxes[best]) < DUPLICATE_OVERLAP]
        box = boxes[best]
        kp_xy = result.keypoints.xy[best].cpu().numpy()
        kp_conf = result.keypoints.conf[best].cpu().numpy()
        axis = body_axis(kp_xy, kp_conf, box, KEYPOINT_CONF)
        if axis is None:
            skipped['no_body_direction'] += 1
            continue
        center, angle, length, axis_source = axis

        view = views.get(source.name, args.default_view)
        jacket = life_jacket_fraction(image, box)
        attire = attire_overrides.get(
            source.name, ATTIRE_LIFE_JACKET if jacket >= LIFE_JACKET_FRACTION else ATTIRE_SWIMWEAR)
        annotation = audit.get(str(source), {})
        text = caption(view, attire, annotation.get('submersion'),
                       annotation.get('water_crosses_body'))
        group = str(groups.get(str(source), {}).get('source_group') or f'desktop_{source.stem}')

        photo_reasons = Counter()
        for variant in range(args.variants):
            final_length = float(rng.uniform(*args.drone_length))
            jpeg_quality = int(rng.integers(args.jpeg_quality[0], args.jpeg_quality[1] + 1))
            accepted, reason = None, None
            for zoom in ZOOM_OUT_STEPS:
                # Zooming out keeps the swimmer final_length drone pixels long;
                # only the window around them grows.
                built = drone_scale_canvas(image, center, length * zoom,
                                           final_length=final_length * zoom,
                                           jpeg_quality=jpeg_quality,
                                           pad_person_boxes=boxes,
                                           max_pad_fraction=args.max_pad_fraction)
                if built is None:
                    reason = reason or 'swimmer_too_large_for_photo'
                    break                       # zooming out only adds padding
                canvas, (x0, y0, side), canvas_center, pad_fraction = built
                offset = max(abs(canvas_center[0] - GEN_SIZE / 2),
                             abs(canvas_center[1] - GEN_SIZE / 2))
                if offset > MAX_CENTER_OFFSET * GEN_SIZE:
                    reason = 'swimmer_at_photo_edge'
                    break
                scale = GEN_SIZE / side
                points = [((x - x0) * scale, (y - y0) * scale)
                          for (x, y), score in zip(kp_xy, kp_conf) if score >= KEYPOINT_CONF]
                for _ in range(4):
                    mask, record = broad_edit_region(
                        GEN_SIZE, rng, angle_deg=angle,
                        center=(round(canvas_center[0]), round(canvas_center[1])))
                    if mask_covers(mask, points, margin=round(.015 * GEN_SIZE)):
                        break
                else:
                    reason = 'mask_misses_body_keypoints'
                    continue                    # try the next zoom-out step
                # Other swimmers may stay visible as context, but a person cut
                # in half by the mask would teach partial bodies.
                if any(overlaps_mask(boxes[i], mask, x0, y0, scale) for i in others):
                    reason = 'other_person_overlaps_mask'
                    break
                accepted = (canvas, x0, y0, side, scale, pad_fraction, zoom, mask, record)
                break
            if accepted is None:
                photo_reasons[reason] += 1
                continue
            canvas, x0, y0, side, scale, pad_fraction, zoom, mask, record = accepted

            stem = f'desktop277_{index:03d}_v{variant}'
            image_path = args.output / 'images' / f'{stem}.png'
            mask_path = args.output / 'masks' / f'{stem}.png'
            cv2.imwrite(str(image_path), canvas)
            cv2.imwrite(str(mask_path), mask)
            items.append({
                'filename': image_path.name, 'path': str(image_path.resolve()),
                'mask_path': str(mask_path.resolve()), 'source_path': str(source),
                'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                'width': GEN_SIZE, 'height': GEN_SIZE,
                'person_width': round(length * scale), 'person_height': round(length * scale * .4),
                'group': group, 'mask_basis': 'body_axis_edit_region',
                'person_box_xyxy': [int(round(v)) for v in box],
                'body_angle_deg': round(angle, 2), 'axis_source': axis_source,
                'drone_length_px': round(final_length, 1),
                'pad_fraction': round(pad_fraction, 3), 'zoom_out': zoom,
                'life_jacket_fraction': round(jacket, 4), 'attire': attire, 'viewpoint': view,
                'submersion_annotation': annotation.get('submersion'),
                'water_crosses_body': annotation.get('water_crosses_body'),
                'mask': record, 'role': 'desktop_real_photo', 'caption': text,
                'source_rights': 'unverified',
            })
            if not any(item['source_path'] == str(source) for item in items[:-1]):
                tiles.append(preview_tile(canvas, mask, record, f'{stem} | {text}'))
        if photo_reasons and not any(item['source_path'] == str(source) for item in items):
            # Count a photo once, by its most frequent reason, only if no variant survived.
            skipped[photo_reasons.most_common(1)[0][0]] += 1
        if (index + 1) % 25 == 0:
            print(f'[pairs] {index + 1}/277 photos, {len(items)} canvases', flush=True)

    if not items:
        raise RuntimeError(f'no usable canvases; skip reasons: {dict(skipped)}')
    # Desktop images from the same source stay together. Groups are ordered by a
    # fixed hash, so the split is repeatable, and about 12% of them (at least 3)
    # are held out. The old "at least 10 groups" rule held out a third of a
    # small dataset. Both variants of a photo share its group, so neither leaks.
    desktop_groups = sorted({item['group'] for item in items},
                            key=lambda group: hashlib.sha256(group.encode()).hexdigest())
    val_count = min(len(desktop_groups) - 1,
                    max(3, round(VALIDATION_FRACTION * len(desktop_groups))))
    val_groups = set(desktop_groups[:val_count])
    for item in items:
        item['split'] = 'validation' if item['group'] in val_groups else 'train'

    # Contact-sheet pages: canvas | masked input | mask with head->feet arrow.
    for page, offset in enumerate(range(0, len(tiles), 20)):
        chunk = tiles[offset:offset + 20]
        chunk += [np.zeros_like(chunk[0])] * ((-len(chunk)) % 2)
        sheet = np.vstack([np.hstack(chunk[i:i + 2]) for i in range(0, len(chunk), 2)])
        cv2.imwrite(str(args.output / 'previews' / f'pairs_{page:02d}.jpg'), sheet,
                    [cv2.IMWRITE_JPEG_QUALITY, 92])

    manifest = {'items': items}
    (args.output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    (args.output / 'pairs.json').write_text(json.dumps(manifest, indent=2) + '\n')
    (args.output / 'decisions.json').write_text(
        json.dumps({item['filename']: True for item in items}, indent=2) + '\n')
    (args.output / 'captions.json').write_text(
        json.dumps({item['filename']: item['caption'] for item in items}, indent=2) + '\n')
    stats = {
        'desktop_images': len(files),
        'photos_used': len({item['source_path'] for item in items}),
        'all_pairs': len(items),
        'train_pairs': sum(item['split'] == 'train' for item in items),
        'validation_pairs': sum(item['split'] == 'validation' for item in items),
        'skipped_photos': dict(skipped),
        'settings': {'only_partial': args.only_partial, 'only_view': args.only_view, 'drone_length': args.drone_length,
                     'jpeg_quality': args.jpeg_quality, 'variants': args.variants},
        'attire': dict(Counter(item['attire'] for item in items)),
        'viewpoint': dict(Counter(item['viewpoint'] for item in items)),
        'axis_source': dict(Counter(item['axis_source'] for item in items)),
        'submersion': dict(Counter(str(item['submersion_annotation']) for item in items)),
        'captions': dict(Counter(item['caption'] for item in items)),
    }
    (args.output / 'summary.json').write_text(json.dumps(stats, indent=2) + '\n')
    print(json.dumps(stats, indent=2), flush=True)


if __name__ == '__main__':
    main()