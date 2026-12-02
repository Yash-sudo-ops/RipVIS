"""Conservatively annotate the Desktop swimmer photos for native inpainting.

This is a visual audit of contact sheets, with native-size checks of the named
near misses. It does not infer hidden anatomy or silently approve stock previews
for training. Source photographs are never edited or copied.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = Path('/home/cvl_project_ss26_dumitriu/Desktop/training dataset')
DEFAULT_OUTPUT = ROOT / 'dataset_audits' / 'desktop_submersion_annotations_20261026_v3'
IMAGE_SUFFIXES = {'.jpg', '.jpeg', '.png', '.webp', '.avif'}

# Labels below are from the contact-sheet screen plus individual native-size
# inspection. They are deliberately sparse: unknown is safer than an invented
# waterline or an assumed underwater leg.
NESTED_REVIEWS = {
    '305.jpeg': dict(viewpoint='overhead', pose='prone_swimming',
                     visible_parts=['head', 'torso', 'both_arms', 'both_legs'],
                     above_water=['head', 'upper_back'], underwater=[],
                     water_crosses_body='yes_upper_back',
                     submersion='uncertain',
                     reason='good_pose_and_wake_but_hips_and_legs_not_verifiably_underwater'),
    '541.jpeg': dict(viewpoint='oblique', pose='prone_swimming',
                     visible_parts=['head', 'torso', 'both_arms', 'legs_partly_refracted'],
                     above_water=['head', 'shoulders'], underwater=['hips', 'legs'],
                     water_crosses_body='yes_torso_and_hips',
                     submersion='partial',
                     reason='visual_match_but_preview_resolution_and_training_rights_unverified'),
    '573.jpeg': dict(viewpoint='overhead', pose='uncertain',
                     visible_parts=['torso', 'arms', 'legs'], above_water=[],
                     underwater=['legs'], water_crosses_body='uncertain',
                     submersion='uncertain',
                     reason='underwater_texture_reference_but_head_and_pose_unclear'),
    '511.jpeg': dict(viewpoint='overhead', pose='back_float',
                     visible_parts=['head', 'torso', 'both_arms', 'both_legs'],
                     above_water=['head', 'torso'], underwater=[],
                     water_crosses_body='no_clear_crossing', submersion='surface_float',
                     reason='floating_on_surface_not_prone_swimming'),
    '514.jpeg': dict(viewpoint='oblique', pose='back_float',
                     visible_parts=['head', 'torso', 'both_arms', 'both_legs'],
                     above_water=['head', 'torso'], underwater=[],
                     water_crosses_body='uncertain', submersion='surface_float',
                     reason='floating_on_surface_not_prone_swimming'),
    '499.jpeg': dict(viewpoint='water_level', pose='prone_swimming',
                     visible_parts=['head', 'one_arm'], above_water=['head', 'one_arm'],
                     underwater=[], water_crosses_body='uncertain',
                     submersion='uncertain',
                     reason='lower_body_hidden_and_not_overhead'),
}

POSE_REFERENCES = {
    '383.jpeg', '386.jpeg', '387.jpeg', '388.jpeg', '389.jpeg',
    '390.jpeg', '399.jpeg', '411.jpeg', '475.jpeg', '477.jpeg',
    '480.jpeg', '487.jpeg', '502.jpeg', '504.jpeg', '508.jpeg',
}
SURFACE_REFERENCES = {'305.jpeg', '541.jpeg', '573.jpeg'}

# Explicit contact-sheet observations. Unlisted photos remain unknown instead
# of receiving a guessed pose or a made-up submersion label.
OVERHEAD = {8, 10, 21, 22, 26, 34, 42, 43, 48, 53, 57, 65, 72, 80,
            82, 88, 91, 93, 107, 108, 109, 116, 118, 122, 123, 126,
            127, 132, 148, 169, 170, 174, 178, 180, 210, 218, 220,
            222, 226, 227, 231, 237, 239, 244, 249, 250, 253, 259,
            268, 269, 289, 293, 302, 305, 313, 314, 316, 323, 331,
            338, 340, 341, 343, 344, 345, 353, 359, 362, 424, 439,
            441, 468, 469, 511, 517, 524, 530, 573, 584, 602, 620}
BACK_FLOAT = {10, 11, 14, 18, 19, 21, 24, 26, 29, 34, 42, 43, 45,
              48, 53, 57, 65, 72, 74, 75, 79, 80, 82, 88, 89, 91,
              93, 96, 98, 99, 100, 105, 107, 108, 109, 116, 118,
              120, 122, 123, 126, 127, 132, 133, 148, 151, 169,
              170, 174, 178, 180, 181, 210, 218, 220, 222, 225,
              226, 227, 231, 232, 237, 239, 240, 244, 249, 250,
              253, 257, 259, 268, 269, 289, 293, 302, 313, 314,
              316, 323, 331, 338, 340, 341, 343, 344, 345, 353,
              359, 362, 424, 429, 439, 441, 468, 469, 511, 514,
              517, 524, 530, 584, 590, 600, 602, 620}
PRONE_SWIM = {305, 383, 386, 387, 388, 389, 390, 399, 411, 475,
              477, 480, 487, 499, 502, 504, 508, 541}

MASK_EXAMPLES = {
    # normalized center, half-width and half-height of broad water-interaction
    # ellipses. These are reference masks, never training-approved masks.
    '305.jpeg': (0.51, 0.59, 0.32, 0.25),
    '541.jpeg': (0.50, 0.52, 0.50, 0.37),
}


def sharpness_score(image: Image.Image) -> float:
    gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    return round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 2)


def make_reference_mask(image: Image.Image, geometry: tuple[float, ...]) -> Image.Image:
    cx, cy, rx, ry = geometry
    width, height = image.size
    mask = Image.new('L', image.size, 0)
    draw = ImageDraw.Draw(mask)
    if image.size == (612, 408):
        # This edge-to-edge pool swimmer needs a broad quadrilateral so both
        # hands and the trailing foot are covered; an ellipse clipped them.
        draw.polygon([(0, 50), (611, 35), (611, 315), (0, 365)], fill=255)
        return mask
    draw.ellipse(((cx-rx)*width, (cy-ry)*height,
                  (cx+rx)*width, (cy+ry)*height), fill=255)
    return mask


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=DEFAULT_SOURCE)
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f'refusing to overwrite {args.output}')
    nested = args.source / 'training dataset 1'
    files = sorted(p for p in args.source.iterdir()
                   if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES)
    files += sorted(p for p in nested.iterdir()
                    if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES)
    prior = json.loads((ROOT / 'dataset_audits' /
                        'desktop_training_review_20261019' /
                        'manifest.json').read_text())
    prior_by_name = {item['filename']: item for item in prior['items']}
    stock_rows = json.loads((nested / 'images_metadata.json').read_text())
    stock_by_name = {row['filename']: row for row in stock_rows}
    args.output.mkdir(parents=True)
    (args.output / 'reference_mask_previews').mkdir()

    items = []
    for path in files:
        with Image.open(path) as opened:
            image = ImageOps.exif_transpose(opened).convert('RGB')
        name = path.name
        is_nested = path.parent == nested
        review = NESTED_REVIEWS.get(name) if is_nested else None
        old = prior_by_name.get(name) if not is_nested else None
        stock = stock_by_name.get(name) if is_nested else None
        status = ('candidate_pending_source' if is_nested and name == '541.jpeg'
                  else 'reference_only' if review and name in SURFACE_REFERENCES
                  else 'reference_only' if is_nested and name in POSE_REFERENCES
                  else 'reference_only' if old and old['status'] == 'review_only'
                  else 'reject')
        reason = (review['reason'] if review else
                  'pose_reference_not_complete_overhead_submersion'
                  if is_nested and name in POSE_REFERENCES else
                  old['reason'] if old else
                  'contact_sheet_did_not_verify_all_core_criteria')
        if stock:
            rights = 'stock_preview_training_rights_unverified'
            source = stock.get('source_url')
            group = f"getty_{stock.get('id')}"
        else:
            rights = 'training_rights_unverified'
            source = 'desktop_local_file'
            group = f'desktop_{name}'
        item = {
            'filename': name,
            'source_path': str(path.resolve()),
            'source_group': group,
            'source_url': source,
            'width': image.width,
            'height': image.height,
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'sharpness_laplacian_variance': sharpness_score(image),
            # Null means not annotated because this photograph did not pass
            # the core screen; it is not a training label or a negative class.
            'visible_parts': review['visible_parts'] if review else None,
            'above_water': review['above_water'] if review else None,
            'underwater': review['underwater'] if review else None,
            'water_crosses_body': review['water_crosses_body'] if review else None,
            'submersion': review['submersion'] if review else None,
            'rights_status': rights,
            'status': status,
            'reason': reason,
            'visual_target_match': 'promising' if is_nested and name == '541.jpeg' else 'not_verified',
            'training_blockers': (['leg_count_not_fully_resolved', 'preview_resolution', 'training_rights_unverified']
                                  if is_nested and name == '541.jpeg' else []),
            'approved_for_training': False,
            'annotation_basis': 'native_size_check' if review else 'contact_sheet_screen',
            'annotation_state': 'detailed_reference' if review else 'screened_not_detailed',
            'training_caption': None,
            'training_pair': None,
            'inpaint_mask_path': None,
        }
        if is_nested and name in MASK_EXAMPLES:
            mask = make_reference_mask(image, MASK_EXAMPLES[name])
            prefix = args.output / 'reference_mask_previews' / path.stem
            mask.save(prefix.with_name(prefix.name + '_binary.png'))
            overlay = Image.blend(image, Image.new('RGB', image.size, '#ff3b3b'), 0.28)
            image.paste(overlay, (0, 0), mask)
            image.save(prefix.with_name(prefix.name + '_overlay.jpg'), quality=92)
            item['inpaint_mask_path'] = str(prefix.with_name(prefix.name + '_binary.png'))
            item['mask_use'] = 'preview_only_not_training_approved'
        items.append(item)

    summary = {
        'total': len(items),
        'status_counts': dict(Counter(item['status'] for item in items)),
        'core_training_pairs': 0,
        'visual_candidates_pending_source': 1,
        'reference_masks': len(MASK_EXAMPLES),
        'detailed_reference_annotations': len(NESTED_REVIEWS),
        'method': 'contact-sheet screen of all source photos; native-size review of named near misses',
        'note': 'Null means not annotated; uncertain means a reviewed photo does not establish the fact. Neither is a training label.',
    }
    (args.output / 'manifest.json').write_text(json.dumps({
        'criteria': ('complete connected swimming anatomy in water, '
                     'head/upper body above, hips/legs visibly underwater, '
                     'water crossing body, sharp native resolution, rights verified; '
                     'viewpoint and pool/open-water domain are preferences, not automatic rejection rules'),
        'items': items,
    }, indent=2) + '\n')
    (args.output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    (args.output / 'training_pairs.json').write_text(json.dumps({
        'description': 'Only explicitly approved images with original targets, truthful captions and broad masks belong here.',
        'items': [],
    }, indent=2) + '\n')
    (args.output / 'README.md').write_text(
        '# Desktop swimmer annotation audit\n\n'
        'This folder records a conservative visual screen. Viewpoint is a soft '
        'preference. One photo, 541.jpeg, is a promising visual candidate because '
        'it shows a swimming person with upper body above and hips/legs beneath '
        'crossing water. It remains pending because this is a small stock preview '
        'with unverified training rights. No image is approved for training yet. '
        '`reference_only` and `candidate_pending_source` masks must not be loaded '
        'into core training.\n\n'
        '## Labels\n\n'
        'Visible body regions, above/underwater regions, '
        '`water_crosses_body`, and `submersion` are detailed only for images '
        'checked at native size. Null means a rejected or screened image was not '
        'given a detailed anatomy annotation. Uncertain means that even native '
        'inspection could not establish the property. Neither value is a trainable '
        'label. Laplacian '
        'variance is a screening score, not proof of swimmer sharpness.\n\n'
        '## Inpainting mask rule\n\n'
        'For a future approved image, use the original photograph as target and a '
        'broad binary ellipse/rotated rectangle around the whole person and nearby '
        'water disturbance as the white repaint region. Keep unaffected context '
        'black. The masks here demonstrate that geometry for near misses only. '
        'Do not use tight person silhouettes or infer invisible underwater limbs.\n\n'
        '`training_pairs.json` is intentionally empty. This audit is not wired '
        'into the LoRA trainer; it cannot teach the model until suitable real '
        'images are approved and the training loader consumes their actual '
        'photograph, caption, and broad mask.\n\n'
        'Getty preview URLs in `images_metadata.json` establish provenance, not '
        'model-training rights. Verify rights and obtain full-resolution originals '
        'before using those files for training.\n'
    )
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
