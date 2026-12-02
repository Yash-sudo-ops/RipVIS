"""Build explicit real-photo inpainting pairs for a small SDXL pilot.

Copies source pixels into an isolated snapshot, writes one binary interaction
mask and one truthful caption per image, and keeps source groups separate for
train/validation. This selection is a pilot, not a claim of final suitability.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
DESKTOP = Path('/home/cvl_project_ss26_dumitriu/Desktop/training dataset/training dataset 1')
DEFAULT_OUTPUT = ROOT / 'dataset_sources' / 'partial_swimmer_pilot_pairs_20261026_v2'
SDS_AUDIT = ROOT / 'dataset_audits' / 'diverse_sharp_submerged_pose_v1_20261016'

# Original photos only; no synthetic water, cutouts, or copied people.
# Captions describe actual visible properties, including flotation garments.
DESKTOP_SAMPLES = {
    '305.jpeg': ('Overhead photograph of one adult swimming face down in turquoise sea, '
                 'dark trunks, both arms and legs connected, water and foam crossing the '
                 'upper back, legs trailing at the surface.', 'desktop_305', 'train'),
    '541.jpeg': ('Oblique pool photograph of one adult swimmer moving face forward, '
                 'head and shoulders above the water, both arms reaching forward, '
                 'hips and legs visible through water and foam.', 'desktop_541', 'train'),
    '8.jpeg': ('Overhead pool photograph of one face-down swimmer, two extended arms '
               'and two trailing legs visible through translucent blue water, '
               'face beneath the surface.', 'desktop_8', 'train'),
}
SDS_SAMPLES = {
    'sds_train_000_10265.jpg': ('Overhead drone photograph of one swimmer in dark clothing '
                                'at the surface, head and arms visible with legs under rippled water.',
                                'sds_sequence_102', 'train'),
    'sds_val_000_10430.jpg': ('Overhead drone photograph of one adult in dark swimwear '
                              'swimming in green sea, connected head, torso and limbs, '
                              'splashing water crossing the body.', 'sds_sequence_104', 'validation'),
    'sds_train_001_5336.jpg': ('Overhead drone photograph of one swimmer in light green '
                               'shorts, head near the surface, two arms forward and '
                               'legs visible through pale water.', 'sds_sequence_5336', 'train'),
    'sds_train_002_5532.jpg': ('Overhead drone photograph of one swimmer in green trunks, '
                               'one arm outstretched and one arm bent, both legs visible '
                               'through rippling green water.', 'sds_sequence_55', 'validation'),
    'sds_train_002_5393.jpg': ('Overhead drone photograph of one swimmer in dark shorts, '
                               'one arm reaching outward, complete torso and kicking '
                               'legs beneath pale sea water.', 'sds_sequence_5393', 'train'),
    'sds_train_002_5427.jpg': ('Overhead drone photograph of one swimmer with both arms '
                               'forward, dark clothing, lower legs beneath green surface '
                               'ripples.', 'sds_sequence_5427', 'train'),
    'sds_train_000_10195.jpg': ('Overhead drone photograph of one adult in a black wetsuit '
                                'sculling at the sea surface, head and upper torso above '
                                'water, dark lower body partly covered by waves.',
                                'sds_sequence_101', 'train'),
    'sds_train_000_10190.jpg': ('Overhead drone photograph of one adult in a black wetsuit '
                                'sculling in green sea water, arms open with lower body '
                                'beneath the ripples.', 'sds_sequence_101', 'train'),
    'sds_val_000_3478.jpg': ('Oblique drone photograph of one adult swimmer in a green top '
                             'at the sea surface, arms extended and legs partly visible '
                             'through green water.', 'sds_sequence_34', 'train'),
}

# YOLO pose boxes were checked on the actual source crops. The earlier
# center-based rectangles missed swimmers that sit off-center in these images.
SDS_PERSON_BOXES = {
    'sds_train_000_10265.jpg': (76, 112, 198, 341),
    'sds_val_000_10430.jpg': (132, 49, 303, 150),
    'sds_train_001_5336.jpg': (106, 45, 261, 127),
    'sds_train_002_5532.jpg': (94, 57, 269, 140),
    'sds_train_002_5393.jpg': (117, 67, 303, 162),
    'sds_train_002_5427.jpg': (105, 41, 269, 92),
    'sds_train_000_10195.jpg': (163, 57, 366, 160),
    'sds_train_000_10190.jpg': (146, 50, 338, 157),
    'sds_val_000_3478.jpg': (177, 94, 388, 226),
}


def broad_mask(filename: str, shape: tuple[int, int], person_width: int,
               person_height: int) -> np.ndarray:
    height, width = shape
    mask = np.zeros(shape, np.uint8)
    if filename == '305.jpeg':
        cv2.ellipse(mask, (312, 225), (195, 94), 0, 0, 360, 255, -1)
    elif filename == '541.jpeg':
        polygon = np.array([(0, 50), (width - 1, 35),
                            (width - 1, 315), (0, 365)], np.int32)
        cv2.fillPoly(mask, [polygon], 255)
    elif filename == '8.jpeg':
        cv2.ellipse(mask, (275, 221), (220, 170), -12, 0, 360, 255, -1)
    else:
        x0, y0, x1, y1 = SDS_PERSON_BOXES[filename]
        pad_x = round((x1 - x0) * 0.30)
        pad_y = round((y1 - y0) * 0.30)
        x0, x1 = max(0, x0 - pad_x), min(width - 1, x1 + pad_x)
        y0, y1 = max(0, y0 - pad_y), min(height - 1, y1 + pad_y)
        cv2.rectangle(mask, (x0, y0), (x1, y1), 255, -1)
    if not np.any(mask == 255) or not np.any(mask == 0):
        raise ValueError(f'empty or full mask for {filename}')
    return mask


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f'refusing to overwrite {args.output}')
    src_manifest = json.loads((SDS_AUDIT / 'manifest.json').read_text())['items']
    by_name = {item['filename']: item for item in src_manifest}
    args.output.mkdir(parents=True)
    for sub in ('images', 'masks', 'previews'):
        (args.output / sub).mkdir()
    items, captions, decisions, tiles = [], {}, {}, []
    selections = [(name, DESKTOP / name, *details, None)
                  for name, details in DESKTOP_SAMPLES.items()]
    selections += [(name, Path(by_name[name]['path']), *details, by_name[name])
                   for name, details in SDS_SAMPLES.items()]
    for name, source, caption, group, split, metadata in selections:
        raw = cv2.imread(str(source))
        if raw is None:
            raise FileNotFoundError(source)
        height, width = raw.shape[:2]
        if metadata:
            person_width, person_height = (int(metadata['person_width']),
                                           int(metadata['person_height']))
        elif name == '305.jpeg':
            person_width, person_height = 225, 65
        elif name == '541.jpeg':
            person_width, person_height = 600, 245
        else:
            person_width, person_height = 280, 325
        mask = broad_mask(name, (height, width), person_width, person_height)
        stem = ('desktop_' if metadata is None else 'sds_') + source.stem
        target = args.output / 'images' / f'{stem}.png'
        mask_path = args.output / 'masks' / f'{stem}.png'
        cv2.imwrite(str(target), raw)
        cv2.imwrite(str(mask_path), mask)
        masked = raw.copy()
        masked[mask > 0] = 0
        tile = np.hstack((raw, masked))
        scale = min(450 / tile.shape[1], 185 / tile.shape[0])
        tile = cv2.resize(tile, (max(1, round(tile.shape[1] * scale)),
                                 max(1, round(tile.shape[0] * scale))),
                          interpolation=cv2.INTER_AREA)
        canvas = np.full((215, 460, 3), 238, np.uint8)
        x = (460 - tile.shape[1]) // 2
        canvas[:tile.shape[0], x:x + tile.shape[1]] = tile
        cv2.putText(canvas, f'{stem[:45]}  {split}', (6, 207),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.43, (20, 20, 20), 1, cv2.LINE_AA)
        tiles.append(canvas)
        items.append({
            'filename': target.name,
            'path': str(target.resolve()),
            'mask_path': str(mask_path.resolve()),
            'source_path': str(source.resolve()),
            'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
            'width': width, 'height': height,
            'person_width': person_width, 'person_height': person_height,
            'group': group, 'split': split,
            'role': 'real_photo_pilot',
            'caption': caption,
        })
        captions[target.name] = caption
        decisions[target.name] = True
    columns = 3
    sheet = np.vstack([np.hstack(tiles[i:i + columns])
                       for i in range(0, len(tiles), columns)])
    cv2.imwrite(str(args.output / 'previews' / 'training_pairs.jpg'), sheet,
                [cv2.IMWRITE_JPEG_QUALITY, 93])
    (args.output / 'manifest.json').write_text(json.dumps({'items': items}, indent=2) + '\n')
    (args.output / 'captions.json').write_text(json.dumps(captions, indent=2) + '\n')
    (args.output / 'decisions.json').write_text(json.dumps(decisions, indent=2) + '\n')
    (args.output / 'pairs.json').write_text(json.dumps({
        'description': 'Original-photo target, broad binary interaction mask, truthful caption',
        'items': items,
    }, indent=2) + '\n')
    print(f'{len(items)} pairs, {sum(i["split"] == "train" for i in items)} train, '
          f'{sum(i["split"] == "validation" for i in items)} validation')


if __name__ == '__main__':
    main()
