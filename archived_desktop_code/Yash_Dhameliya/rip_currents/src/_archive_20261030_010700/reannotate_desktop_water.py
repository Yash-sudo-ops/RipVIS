"""Add independent anatomy/water observations to every Desktop photo audit row.

Viewpoint and training eligibility never suppress the observations. Labels are
coarse visual observations from the existing contact sheets; doubtful hidden
anatomy is marked not_resolvable instead of being invented.
"""

from __future__ import annotations

import json
import shutil
from collections import Counter
from pathlib import Path

from annotate_desktop_submersion import BACK_FLOAT, PRONE_SWIM, ROOT


SOURCE = ROOT / 'dataset_audits' / 'desktop_submersion_annotations_20261026_v3'
OUTPUT = ROOT / 'dataset_audits' / 'desktop_submersion_annotations_20261026_v5'
PRIOR = ROOT / 'dataset_audits' / 'desktop_training_review_20261019' / 'manifest.json'

# Manually screened from the 14 nested contact sheets. These photos visibly
# have water over at least one body region, rather than only adjacent water.
WATER_OVER_BODY = {
    8, 11, 18, 21, 24, 29, 43, 45, 53, 65, 79, 82, 88, 90, 91, 94,
    96, 98, 99, 105, 107, 108, 109, 116, 118, 120, 121, 122, 126,
    127, 132, 133, 139, 148, 151, 169, 170, 174, 178, 180, 181,
    210, 218, 220, 222, 225, 226, 227, 231, 232, 237, 239, 240,
    241, 244, 246, 250, 253, 254, 257, 259, 268, 269, 277, 289,
    293, 302, 305, 313, 314, 316, 323, 331, 338, 340, 341, 343,
    344, 345, 353, 362, 383, 386, 387, 388, 389, 390, 399, 411,
    413, 424, 429, 439, 441, 468, 469, 470, 475, 477, 480, 487,
    490, 499, 502, 504, 508, 511, 514, 516, 517, 518, 524, 530,
    537, 539, 541, 545, 573, 579, 584, 600, 602, 607, 610,
}

# Clear waterlines on vertical or nearly vertical people. These are valid
# water-occlusion examples even when their posture is not a target swim pose.
UPRIGHT_IN_WATER = {
    1, 2, 4, 5, 6, 7, 9, 12, 13, 15, 16, 17, 19, 41, 49, 50, 51,
    61, 63, 90, 110, 114, 121, 128, 131, 139, 140, 145, 158,
    246, 255, 271, 273, 280, 291, 295, 332, 334, 358, 382,
    385, 395, 396, 397, 409, 417, 448, 478, 479, 482, 485,
    490, 492, 493, 494, 496, 497, 501, 505, 506, 509, 510,
    512, 513, 515, 519, 522, 523, 532, 539, 540, 543, 544,
    548, 550, 551, 553, 554, 556, 557, 558, 559, 560, 561,
    570, 575, 583, 586, 588, 589, 592, 595, 597, 598, 601,
    603, 604, 605, 613, 614, 621,
}

# Contact sheets show the head, torso and both pairs of limbs. This is a
# coarse whole-body observation, not a pixel-accurate joint annotation.
WHOLE_BODY_VISIBLE = {
    8, 21, 22, 26, 34, 42, 43, 48, 53, 57, 65, 72, 80, 82,
    88, 91, 93, 99, 107, 108, 109, 116, 118, 120, 122, 123,
    126, 127, 132, 148, 169, 170, 174, 178, 180, 210, 218,
    220, 222, 226, 227, 231, 232, 237, 239, 244, 249,
    250, 253, 257, 259, 268, 269, 289, 293, 302, 305,
    314, 316, 323, 331, 338, 340, 341, 343, 344, 345,
    353, 359, 362, 424, 439, 441, 468, 469, 511, 514,
    517, 524, 530, 541, 573, 584, 600, 602, 620,
}

# An underwater camera viewpoint means no above-surface part can be inferred.
FULLY_UNDERWATER_VIEW = {410, 412, 577}
TINY_OR_DISTANT = {3, 22, 26, 34, 48, 72, 106, 109, 118, 123,
                   148, 170, 220, 231, 249, 341, 359, 488, 517,
                   620, 621}

# Prior top-level sheet indices with visible water over the person's body.
TOP_WATER_OVER = {0, 1, 3, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15,
                  16, 17, 19, 20, 21, 22, 23, 25, 26, 27, 28,
                  29, 30, 31, 32, 33, 34, 35, 36, 37, 38,
                  40, 41, 42, 43, 44, 45, 46, 47, 48, 49,
                  50, 51, 52, 53, 54, 55, 56, 57, 58}
TOP_WHOLE_BODY = {3, 7, 14, 20, 21, 22, 25, 26, 27, 28, 29,
                  31, 32, 33, 35, 37, 40, 41, 43, 44, 47,
                  48, 50, 53, 54, 57, 58}
TOP_UPRIGHT = {1, 2, 4, 5, 9, 10, 13, 15, 16, 19, 23, 38, 42, 49, 52}
TOP_UNDERWATER_VIEW = {3, 43, 51, 52, 53, 54}
TOP_INDEX_BY_NAME = {
    item['filename']: item['index'] for item in json.loads(PRIOR.read_text())['items']
}

# Additional contact-sheet observations for photos whose broad category would
# otherwise leave only a generic water label in the sparse annotation export.
HEAD_AT_WATERLINE = {
    '77.jpeg', '78.jpeg', '92.jpeg', '149.jpeg', '154.jpeg',
    '235.jpeg', '363.jpeg', '473.jpeg', '507.jpeg', '555.jpeg',
    '585.jpeg', '593.jpeg', '596.jpeg', '611.jpeg', '612.jpeg',
    '615.jpeg', '616.jpeg', '617.jpeg', '618.jpeg', '619.jpeg',
    'beach-1835781_1920-1.jpg',
}
ARM_STROKE_AT_WATERLINE = {'300.jpeg', '391.jpeg',
                           'file-20201126-15-1h1jzzy.avif'}
SHORE_WADERS = {'3.jpeg', '500.jpeg',
                'photo-1589566823954-99c9a30ced9b.avif'}
FULL_FLOAT_EXTRA = {'9b4f624bd33fd7fbfa7983bcbbd21a5f.jpg',
                    '035_Melanie Monts de Oca 2011 cropped.jpg'}


def observation(row: dict, top_index: int | None) -> dict:
    name = row['filename']
    nested = '/training dataset 1/' in row['source_path']
    number = int(Path(name).stem) if nested and Path(name).stem.isdigit() else None
    water_over = (number in WATER_OVER_BODY if nested else top_index in TOP_WATER_OVER)
    upright = (number in UPRIGHT_IN_WATER if nested else top_index in TOP_UPRIGHT)
    whole = (number in WHOLE_BODY_VISIBLE if nested else top_index in TOP_WHOLE_BODY)
    underwater_view = (number in FULLY_UNDERWATER_VIEW if nested
                       else top_index in TOP_UNDERWATER_VIEW)
    tiny = nested and number in TINY_OR_DISTANT
    float_pose = nested and number in BACK_FLOAT
    swim_pose = nested and number in PRONE_SWIM

    if underwater_view:
        above, below = [], ['visible_body_underwater']
        crossing, depth = 'underwater_view_no_surface_line', 'underwater'
    elif upright:
        above, below = ['head', 'upper_torso'], ['lower_body_occluded_by_water']
        crossing, depth = 'visible_waterline_at_body', 'partial'
    elif water_over:
        above = ['head_or_upper_body_at_surface']
        below = ['body_region_seen_through_or_covered_by_water']
        crossing, depth = 'water_visibly_over_body', 'partial'
    elif float_pose:
        above, below = ['head_or_upper_torso_at_surface'], ['not_resolved']
        crossing, depth = 'surface_contact_without_clear_overbody_water', 'surface_float'
    else:
        above, below = ['not_resolved'], ['not_resolved']
        crossing, depth = 'not_resolved_at_preview_scale', 'not_resolved'

    if whole and not tiny:
        parts = ['head', 'torso', 'two_arms', 'two_legs']
    elif upright:
        parts = ['head', 'upper_torso', 'lower_body_occluded_or_unresolved']
    elif swim_pose:
        parts = ['head', 'torso', 'at_least_one_arm', 'legs_unresolved_if_occluded']
    elif tiny:
        parts = ['person_too_small_for_limb_count']
    else:
        parts = ['partial_or_unresolved_at_preview_scale']

    result = {
        'visible_parts': parts,
        'above_water': above,
        'underwater': below,
        'water_crosses_body': crossing,
        'submersion': depth,
        'water_contact_visible': water_over or upright or float_pose or swim_pose,
        'anatomy_complete_visually': 'yes_coarse' if whole and not tiny else 'not_confirmed',
        'annotation_basis': 'manual_contact_sheet_screen',
        'annotation_confidence': 'low_due_to_small_subject' if tiny else 'medium_contact_sheet',
    }
    # Native-size observations take priority over the coarser sheet labels.
    if row['annotation_basis'] == 'native_size_check':
        for key in ('visible_parts', 'above_water', 'underwater',
                    'water_crosses_body', 'submersion'):
            result[key] = row[key]
        result['annotation_basis'] = 'native_size_check'
        result['annotation_confidence'] = 'native_size_review'
        result['water_contact_visible'] = True
    # Native-size reviews establish more specific surface facts than a small
    # contact sheet. In particular, neither overhead reference has the head
    # demonstrably above the surface, so never infer it from the pose alone.
    if not nested and top_index == 20:
        result.update(above_water=['not_visibly_established'],
                      underwater=['head', 'upper_torso', 'hips', 'legs'],
                      water_crosses_body='translucent_water_over_most_body',
                      submersion='mostly_underwater',
                      annotation_basis='native_size_check')
    if not nested and top_index == 58:
        result.update(above_water=['not_visibly_established'],
                      underwater=['head', 'torso', 'legs'],
                      water_crosses_body='refracted_water_over_most_body',
                      submersion='mostly_underwater',
                      annotation_basis='native_size_check')
    if nested and number == 305:
        result.update(underwater=['upper_back_partly_covered_by_surface_water'],
                      water_crosses_body='water_visibly_over_upper_back',
                      submersion='partial_upper_body_lower_depth_unverified',
                      annotation_basis='native_size_check')
    return result


def factual_annotation(row: dict) -> dict:
    """Keep only positive observations; omit anything not established visually."""
    result = {
        'filename': row['filename'],
        'source_path': row['source_path'],
        'width': row['width'],
        'height': row['height'],
        'water_visible': True,
    }
    for key in ('visible_parts', 'above_water', 'underwater'):
        value = row[key]
        if not isinstance(value, list):
            continue
        observed = [part for part in value if not any(marker in part for marker in
                    ('not_resolved', 'unresolved', 'not_visibly_established',
                     'person_too_small', 'partial_or_unresolved'))]
        if observed:
            result[key] = observed
    crossing = row['water_crosses_body']
    if crossing not in ('uncertain', 'not_resolved_at_preview_scale',
                        'surface_contact_without_clear_overbody_water',
                        'no_clear_crossing', 'underwater_view_no_surface_line'):
        result['water_crosses_body'] = crossing
    submersion = row['submersion']
    if submersion not in ('uncertain', 'not_resolved'):
        result['submersion'] = ('partial' if submersion ==
                                'partial_upper_body_lower_depth_unverified' else submersion)
    if row['water_contact_visible']:
        result['water_contact_visible'] = True
    if row['inpaint_mask_path']:
        result['mask_preview_path'] = row['inpaint_mask_path']
    name = row['filename']
    if name in HEAD_AT_WATERLINE:
        result.setdefault('visible_parts', ['head', 'upper_torso'])
        result.setdefault('above_water', ['head_or_face'])
        result.setdefault('water_crosses_body', 'visible_waterline_at_neck_or_torso')
        result['water_contact_visible'] = True
    elif name in ARM_STROKE_AT_WATERLINE:
        result.setdefault('visible_parts', ['head', 'one_arm', 'upper_torso'])
        result.setdefault('above_water', ['head', 'one_arm'])
        result.setdefault('water_crosses_body', 'water_over_trailing_body')
        result['water_contact_visible'] = True
    elif name in SHORE_WADERS:
        result.setdefault('visible_parts', ['head', 'torso', 'legs'])
        result.setdefault('above_water', ['head', 'torso'])
        result.setdefault('water_crosses_body', 'waterline_at_lower_legs')
        result['water_contact_visible'] = True
    elif name in FULL_FLOAT_EXTRA:
        result.setdefault('visible_parts', ['head', 'torso', 'two_arms', 'two_legs'])
        result.setdefault('above_water', ['head', 'upper_torso'])
        result['water_contact_visible'] = True
    return refine_underwater_details(result)


def refine_underwater_details(result: dict) -> dict:
    """Name submerged regions only when the image supports the assignment."""
    result = dict(result)
    name = result['filename']
    nested = '/training dataset 1/' in result['source_path']
    number = int(Path(name).stem) if nested and Path(name).stem.isdigit() else None
    top_index = None if nested else TOP_INDEX_BY_NAME.get(name)
    value = result.get('underwater', [])

    if value == ['lower_body_occluded_by_water']:
        result['underwater'] = ['hips', 'legs']
        result['underwater_visibility'] = 'occluded_by_water'
    elif value == ['body_region_seen_through_or_covered_by_water']:
        whole_body = (number in WHOLE_BODY_VISIBLE if nested
                      else top_index in TOP_WHOLE_BODY)
        if whole_body:
            result['underwater'] = ['hips', 'legs']
            result['underwater_visibility'] = 'visible_through_surface_water'
        else:
            # Water over an unidentified part does not justify naming limbs.
            result.pop('underwater', None)
    elif value == ['visible_body_underwater']:
        names = set(result.get('visible_parts', []))
        identified = [part for part in ('head', 'torso', 'arms', 'hips', 'legs')
                      if part in names or f'two_{part}' in names]
        if identified:
            result['underwater'] = identified
            result['underwater_visibility'] = 'visible_underwater'
        else:
            result.pop('underwater', None)
    elif value == ['upper_back_partly_covered_by_surface_water']:
        result.pop('underwater', None)
        result['water_covered_parts'] = ['upper_back']
    elif name == '541.jpeg' and value == ['hips', 'legs']:
        result['underwater_visibility'] = 'refracted_visible'
    return result


def screening_record(row: dict) -> dict:
    result = {
        'filename': row['filename'],
        'status': row['status'],
        'reason': row['reason'],
        'approved_for_training': row['approved_for_training'],
    }
    if row['training_blockers']:
        result['training_blockers'] = row['training_blockers']
    return result


def main() -> None:
    if OUTPUT.exists():
        raise FileExistsError(f'refusing to overwrite {OUTPUT}')
    rows = json.loads((SOURCE / 'manifest.json').read_text())['items']
    top = json.loads(PRIOR.read_text())['items']
    top_by_name = {item['filename']: item['index'] for item in top}
    OUTPUT.mkdir(parents=True)
    shutil.copytree(SOURCE / 'reference_mask_previews', OUTPUT / 'reference_mask_previews')
    for row in rows:
        top_index = None if '/training dataset 1/' in row['source_path'] else top_by_name.get(row['filename'])
        row.update(observation(row, top_index))
        row['annotation_state'] = 'water_and_anatomy_screened'
        row.pop('viewpoint', None)
        row.pop('pose', None)
        if row['reason'] == 'pool_or_non_target_view':
            row['legacy_screen_reason'] = row['reason']
            row['reason'] = 'needs_native_pose_anatomy_quality_and_source_review'
        if row['inpaint_mask_path']:
            row['inpaint_mask_path'] = str(OUTPUT / 'reference_mask_previews' /
                                           Path(row['inpaint_mask_path']).name)
    summary = {
        'total_annotated': len(rows),
        'status_counts': dict(Counter(r['status'] for r in rows)),
        'water_visibly_over_body': sum(r['water_crosses_body'] in
                                      {'water_visibly_over_body', 'yes_upper_back',
                                       'yes_torso_and_hips',
                                       'water_visibly_over_upper_back',
                                       'translucent_water_over_most_body',
                                       'refracted_water_over_most_body'} for r in rows),
        'waterline_at_body': sum(r['water_crosses_body'] == 'visible_waterline_at_body'
                                 for r in rows),
        'not_resolved_at_preview_scale': sum(r['water_crosses_body'] in
                                             {'not_resolved_at_preview_scale', 'uncertain'}
                                             for r in rows),
        'core_training_pairs': 0,
        'limitations': ('Coarse per-image visual labels, not pixel-accurate masks or '
                        'verified two-limb counts on tiny/occluded subjects. '
                        'No image is promoted to training solely by these labels.'),
    }
    (OUTPUT / 'manifest.json').write_text(json.dumps({
        'description': 'Observed anatomy and water facts only; missing details are omitted',
        'items': [factual_annotation(row) for row in rows],
    }, indent=2) + '\n')
    (OUTPUT / 'screening_decisions.json').write_text(json.dumps({
        'description': 'Separate audit of training suitability',
        'items': [screening_record(row) for row in rows],
    }, indent=2) + '\n')
    (OUTPUT / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    shutil.copy2(SOURCE / 'training_pairs.json', OUTPUT / 'training_pairs.json')
    (OUTPUT / 'README.md').write_text(
        '# Desktop swimmer anatomy and water observations\n\n'
        '`manifest.json` contains only observed image facts for all 336 images. '
        'Unseen details are omitted instead of being assigned null or uncertain '
        'values. Training decisions are in `screening_decisions.json`. '
        'Water seen over '
        'a person does not by itself prove a natural prone swimmer with complete '
        'anatomy. `not_resolved` is used only when the visual evidence is too '
        'small or obscured to support a stronger claim.\n\n'
        'The broad binary masks in `reference_mask_previews` are example '
        'inpainting regions for 305.jpeg and 541.jpeg, not training-approved '
        'pairs. The training-pair list remains empty because the source photos '
        'have not cleared quality and rights checks.\n'
    )
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
