"""Dataset safety checks for real-swimmer SDXL inpainting training."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from curate_real_swimmers import source_group
from train_real_inpaint_lora import interaction_mask
from sdxl_native_inpaint_smoke import surface_crossing_mask

import numpy as np


def test_seadronessee_adjacent_frames_share_group_across_source_split() -> None:
    assert source_group("sds_train_001_16731.jpg") == source_group(
        "sds_val_000_16732.jpg"
    )


def test_seadronessee_distant_sequences_remain_separate() -> None:
    assert source_group("sds_train_001_16468.jpg") != source_group(
        "sds_train_001_16702.jpg"
    )


def test_interaction_mask_keeps_unmasked_context_at_crop_edge() -> None:
    mask = interaction_mask(256, 320, 280, 180, np.random.default_rng(0), False)
    assert not mask[0].any()
    assert not mask[-1].any()
    assert not mask[:, 0].any()
    assert not mask[:, -1].any()
    assert mask[128, 160] == 255


def test_surface_crossing_mask_is_irregular_water_side_and_inside_edit_region() -> None:
    edit = np.zeros((256, 256), np.uint8)
    import cv2
    cv2.ellipse(edit, (128, 128), (90, 55), 17, 0, 360, 255, -1)
    record = {"center": [128, 128], "angle_deg": 17.0, "axes": [90, 55]}
    mask = surface_crossing_mask(edit, record, np.random.default_rng(3))
    assert np.count_nonzero(mask) > 400
    assert np.count_nonzero(mask) < np.count_nonzero(edit) * 0.65
    assert not np.any((mask > 0) & (edit == 0))
    assert not mask[0].any() and not mask[-1].any()
