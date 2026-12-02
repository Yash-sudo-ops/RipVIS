"""GPU-free checks. Run with `python tests/test_pipeline.py` (or pytest)."""

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import config
from data import SwimmerWindows, load_samples, split_by_group, split_samples
from masks import ellipse_mask
from placement import find_water_spot
from preview import make_preview
from runs import Run, newest_adapter


def make_dataset(root: Path, n: int = 6, missing: int = 1) -> None:
    (root / "images").mkdir(parents=True)
    rng = np.random.default_rng(0)
    meta = []
    for i in range(n):
        name = f"synthetic_{i:05d}.jpg"
        if i >= missing:                                   # the first `missing` images are not on disk
            cv2.imwrite(str(root / "images" / name), rng.integers(0, 255, (540, 960, 3), dtype=np.uint8))
        meta.append({"filename": name, "crop_source": f"crop_{100 + i}_{i // 2}.png",
                     "swimmer_bbox_px": [400, 200, 470, 295]})
    (root / "metadata.json").write_text(json.dumps({"samples": meta}))


def parse(*argv: str) -> config.Config:
    parser = argparse.ArgumentParser()
    config.add_args(parser)
    return config.from_args(parser.parse_args(list(argv)))


def test_every_config_field_is_a_flag() -> None:
    cfg = parse("--steps", "5", "--lr", "0.5", "--no-augment", "--dataset_dir", "/tmp/x")
    assert (cfg.steps, cfg.lr, cfg.augment) == (5, 0.5, False)
    assert cfg.dataset_dir == Path("/tmp/x") and isinstance(cfg.runs_dir, Path)


def test_each_run_gets_its_own_folder() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = parse("--runs_dir", tmp, "--run_name", "a")
        runs = [Run(cfg, "train") for _ in range(3)]
        assert len({r.path for r in runs}) == 3
        saved = json.loads((runs[0].path / "config.json").read_text())
        assert saved["mode"] == "train" and saved["run_name"] == "a" and "argv" in saved


def test_run_recovers_if_transient_output_directory_is_cleaned() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        run = Run(parse("--runs_dir", tmp), "train")
        run.save_json("split.json", {"train": ["a.jpg"]})
        shutil.rmtree(run.path)
        run.log("still running")
        assert json.loads((run.path / "split.json").read_text())["train"] == ["a.jpg"]
        assert "still running" in (run.path / "log.txt").read_text()


def test_newest_adapter_picks_latest() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        assert newest_adapter(Path(tmp)) is None
        for name in ("train_1", "train_2"):
            d = Path(tmp) / name / "lora"
            d.mkdir(parents=True)
            (d / "pytorch_lora_weights.safetensors").write_bytes(b"x")
        assert newest_adapter(Path(tmp)).parent.name == "train_2"


def test_samples_skip_missing_and_split_has_no_overlap() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        make_dataset(Path(tmp) / "ds", n=8, missing=2)
        samples = load_samples(Path(tmp) / "ds")
        assert len(samples) == 6
        train, val = split_by_group(samples, 0.34, seed=0)
        assert val and train and not {s.group for s in train} & {s.group for s in val}


def test_preview_split_holds_out_previewed_images() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "ds"
        make_dataset(root, n=6, missing=0)
        (root / "previews").mkdir()
        meta = json.loads((root / "metadata.json").read_text())
        for i, s in enumerate(meta["samples"]):
            s["preview"] = f"preview_{i:05d}.jpg"
            if i % 2 == 0:
                (root / "previews" / s["preview"]).write_bytes(b"x")
        (root / "metadata.json").write_text(json.dumps(meta))
        train, held = split_samples(load_samples(root), parse("--train_source", "all", "--val_source", "previews"))
        assert len(held) == 3 and all(s.has_preview for s in held) and not any(s.has_preview for s in train)
        train, held = split_samples(load_samples(root), parse("--train_source", "all", "--val_fraction", "0.5"))
        assert train and held and not {s.group for s in train} & {s.group for s in held}


def test_preview_training_uses_clean_corresponding_images() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "ds"
        make_dataset(root, n=8, missing=0)
        (root / "previews").mkdir()
        meta = json.loads((root / "metadata.json").read_text())
        for i, s in enumerate(meta["samples"]):
            s["preview"] = f"preview_{i:05d}.jpg"
            if i < 4:
                (root / "previews" / s["preview"]).write_bytes(b"annotated preview")
        (root / "metadata.json").write_text(json.dumps(meta))
        train, held = split_samples(load_samples(root), parse("--val_fraction", "0.5"))
        chosen = train + held
        assert len(chosen) == 4 and all(s.has_preview for s in chosen)
        assert all(s.image.parent.name == "images" for s in chosen)  # never learn boxes/text/insets


def test_source_silhouette_preserves_pose_instead_of_filling_bbox() -> None:
    from masks import source_silhouette_mask
    bg = np.full((120, 120, 3), (150, 100, 30), np.uint8)
    composite = bg.copy()
    cv2.circle(composite, (60, 38), 8, (30, 40, 180), -1)  # head
    cv2.line(composite, (60, 46), (60, 85), (30, 40, 180), 10)  # torso
    cv2.line(composite, (60, 55), (35, 68), (30, 40, 180), 6)   # arm
    mask = source_silhouette_mask(composite, bg, (25, 25, 85, 100), threshold=10, dilate=0)
    assert mask[13, 35] == 255 and mask[43, 10] == 255
    assert mask[0, 0] == 0 and np.count_nonzero(mask) < mask.size * 0.4


def test_component_aware_silhouette_joins_limb_but_drops_remote_foam() -> None:
    from masks import source_silhouette_mask
    bg = np.full((180, 240, 3), (150, 100, 30), np.uint8)
    composite = bg.copy()
    cv2.ellipse(composite, (110, 90), (34, 12), 0, 0, 360, (25, 30, 190), -1)  # torso
    cv2.line(composite, (142, 88), (177, 78), (25, 30, 190), 7)                 # joined leg
    cv2.line(composite, (75, 88), (47, 68), (25, 30, 190), 6)                  # small joint gap
    cv2.circle(composite, (210, 35), 9, (245, 245, 245), -1)                   # remote whitecap
    mask = source_silhouette_mask(composite, bg, (25, 25, 225, 150), threshold=10, dilate=0)
    assert mask[65, 85] and mask[43, 22]                                       # torso and arm retained
    assert mask[10, 185] == 0                                                  # remote foam removed


def test_interaction_mask_is_wider_but_keeps_subject_shape() -> None:
    from masks import interaction_mask
    subject = np.zeros((160, 220), np.uint8)
    cv2.ellipse(subject, (110, 80), (55, 12), 0, 0, 360, 255, -1)
    expanded = interaction_mask(subject, 0.15)
    assert np.all(expanded[subject > 0] == 255)
    assert np.count_nonzero(expanded) > np.count_nonzero(subject) * 1.8
    assert expanded[0, 0] == 0


def test_freestyle_pose_has_complete_connected_body_controls() -> None:
    from pose_control import freestyle_controls
    pose, subject, interaction, joints = freestyle_controls(512)
    assert pose.shape == (512, 512, 3) and len(joints) == 18
    assert np.all((joints > 0) & (joints < 512))
    count, _, _, _ = cv2.connectedComponentsWithStats((subject > 0).astype(np.uint8), 8)
    assert count == 2
    assert np.count_nonzero(pose) > 500
    assert np.count_nonzero(interaction) > np.count_nonzero(subject)


def test_all_swimmer_pose_templates_have_complete_connected_controls() -> None:
    from pose_control import POSE_NAMES, swimmer_controls
    assert {"freestyle_left", "freestyle_right", "breaststroke"}.issubset(POSE_NAMES)
    for pose_name in POSE_NAMES:
        pose, subject, interaction, joints = swimmer_controls(512, pose_name)
        assert len(joints) == 18 and np.count_nonzero(pose) > 500
        count, _, _, _ = cv2.connectedComponentsWithStats((subject > 0).astype(np.uint8), 8)
        assert count == 2 and np.count_nonzero(interaction) > np.count_nonzero(subject)


def test_pose_aware_submersion_is_stronger_on_legs_than_head() -> None:
    from generate import pose_aware_submerge
    from pose_control import freestyle_controls
    _, subject, _, joints = freestyle_controls(256)
    water = np.full((256, 256, 3), (165, 115, 30), np.uint8)
    person = water.copy()
    person[subject > 0] = (25, 40, 205)
    out = pose_aware_submerge(water, person, subject, joints)
    head = tuple(np.rint(joints[0]).astype(int))
    ankle = tuple(np.rint(joints[10]).astype(int))
    head_change = np.linalg.norm(out[head[1], head[0]].astype(float) - person[head[1], head[0]])
    leg_change = np.linalg.norm(out[ankle[1], ankle[0]].astype(float) - person[ankle[1], ankle[0]])
    assert leg_change > head_change * 2
    assert np.array_equal(out[0, 0], person[0, 0])


def test_depth_aware_alpha_feathers_submerged_edges_more() -> None:
    from recomposite_two_stage import depth_aware_alpha
    mask = np.zeros((96, 96), np.uint8)
    cv2.rectangle(mask, (24, 28), (72, 68), 255, -1)
    opacity = np.zeros((96, 96), np.float32)
    opacity[:, 48:] = 0.65
    alpha = depth_aware_alpha(mask, opacity, 90)[..., 0]
    assert alpha[48, 75] > alpha[48, 21]


def test_water_adaptive_patch_alpha_has_soft_non_rectangular_boundary() -> None:
    from recomposite_two_stage import water_adaptive_patch_alpha
    mask = np.zeros((96, 96), np.uint8)
    cv2.ellipse(mask, (48, 48), (24, 12), 0, 0, 360, 255, -1)
    water = np.full((96, 96, 3), (160, 120, 40), np.uint8)
    alpha = water_adaptive_patch_alpha(mask, water, 90)[..., 0]
    assert 0 < alpha[48, 20] < 1
    assert alpha[48, 48] > alpha[48, 20]
    assert alpha[0, 0] < 0.01


def test_water_colour_matching_preserves_generated_anatomy_pixels() -> None:
    from two_stage_sdxl_smoke import match_generated_water
    source = np.full((64, 64, 3), (180, 130, 40), np.uint8)
    generated = np.full((64, 64, 3), (120, 90, 35), np.uint8)
    anatomy = np.zeros((64, 64), np.uint8)
    cv2.circle(anatomy, (32, 32), 8, 255, -1)
    generated[anatomy > 0] = (20, 40, 210)
    interaction = np.zeros_like(anatomy)
    cv2.circle(interaction, (32, 32), 24, 255, -1)
    matched = match_generated_water(source, generated, anatomy, interaction)
    assert np.array_equal(matched[anatomy > 0], generated[anatomy > 0])


def test_saved_adapter_keeps_every_attention_weight_loadable() -> None:
    """diffusers' key conversion renamed attention LoRA keys so they were ignored on load."""
    import torch
    from diffusers import UNet2DConditionModel
    from peft import LoraConfig
    from safetensors import safe_open
    from train import LORA_TARGETS, save_adapter

    unet = UNet2DConditionModel(
        sample_size=16, in_channels=9, out_channels=4, block_out_channels=(32, 64), layers_per_block=1,
        down_block_types=("DownBlock2D", "CrossAttnDownBlock2D"),
        up_block_types=("CrossAttnUpBlock2D", "UpBlock2D"), cross_attention_dim=32, attention_head_dim=8)
    unet.requires_grad_(False)
    unet.add_adapter(LoraConfig(r=4, lora_alpha=2, target_modules=LORA_TARGETS["attn_ff"]))
    n_modules = sum(hasattr(m, "lora_A") for m in unet.modules())
    with tempfile.TemporaryDirectory() as tmp:
        save_adapter(unet, Path(tmp))
        with safe_open(str(Path(tmp) / "pytorch_lora_weights.safetensors"), "pt") as f:
            keys = list(f.keys())
    assert sum("lora_A" in k for k in keys) == n_modules and not any("lora.down" in k for k in keys)


def test_recolor_changes_only_the_vest() -> None:
    from data import recolor_garments
    window = np.full((200, 200, 3), (150, 120, 20), np.uint8)             # teal water (BGR)
    window[90:110, 90:110] = (0, 140, 255)                                # orange vest
    mask = ellipse_mask(200, (100, 100), 60, 60)
    out = recolor_garments(window, mask, np.random.default_rng(0))
    assert (out[0:50, 0:50] == window[0:50, 0:50]).all()                  # water untouched
    assert np.abs(out[95:105, 95:105].astype(int) - window[95:105, 95:105]).mean() > 30
    plain = np.full((200, 200, 3), (150, 120, 20), np.uint8)
    assert (recolor_garments(plain, mask, np.random.default_rng(0)) == plain).all()   # nothing vivid: no-op


def test_training_submersion_uses_water_only_inside_the_person() -> None:
    from data import submerge_training_target
    water = np.full((160, 160, 3), (155, 110, 35), np.uint8)
    person = water.copy()
    mask = ellipse_mask(160, (80, 80), 42, 110)
    person[mask > 0] = (25, 30, 210)
    out = submerge_training_target(person, water, mask, np.random.default_rng(2), 0.12, 0.3, 0.42)
    assert (out[mask == 0] == person[mask == 0]).all()
    assert np.linalg.norm(out[80, 80].astype(float) - water[80, 80]) < np.linalg.norm(
        person[80, 80].astype(float) - water[80, 80])
    assert np.unique(out[mask > 0].reshape(-1, 3), axis=0).shape[0] > 8


def test_pose_metrics_prefer_one_long_connected_body() -> None:
    from data import Sample, silhouette_pose_metrics
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bg = np.full((180, 220, 3), (150, 110, 35), np.uint8)
        cv2.imwrite(str(root / "bg.png"), bg)
        cfg = parse("--test_frames_dir", str(root), "--silhouette_dilate", "0")

        long = bg.copy()
        cv2.ellipse(long, (110, 90), (65, 12), 0, 0, 360, (20, 30, 210), -1)
        cv2.imwrite(str(root / "long.png"), long)
        good = Sample(root / "long.png", (35, 65, 185, 115), "good", background="bg.png")
        elongation, connected, clipped = silhouette_pose_metrics(good, cfg)
        assert elongation > 2.5 and connected > 0.95 and clipped < 0.15

        fragmented = bg.copy()
        cv2.circle(fragmented, (70, 90), 16, (20, 30, 210), -1)
        cv2.circle(fragmented, (150, 90), 16, (20, 30, 210), -1)
        cv2.imwrite(str(root / "fragmented.png"), fragmented)
        bad = Sample(root / "fragmented.png", (35, 65, 185, 115), "bad", background="bg.png")
        elongation, component, _ = silhouette_pose_metrics(bad, cfg)
        assert component > 0.95 and elongation < cfg.min_pose_elongation


def test_quality_ranks_visible_swimmers_above_invisible_ones() -> None:
    from data import Sample
    from quality import keep_best, quality_scores
    with tempfile.TemporaryDirectory() as tmp:
        rng = np.random.default_rng(0)
        samples = []
        for name, strength in (("visible", 120), ("faint", 0)):
            img = np.full((300, 300, 3), 90, np.uint8)
            img[100:200, 130:170] = np.clip(90 + strength * rng.random((100, 40, 1)), 0, 255)
            cv2.imwrite(str(Path(tmp) / f"{name}.png"), img)
            samples.append(Sample(Path(tmp) / f"{name}.png", (130, 100, 170, 200), name))
        scores = quality_scores(samples)
        assert scores[0] > scores[1]
        assert keep_best(samples, scores, 0.5) == [samples[0]] and keep_best(samples, scores, 1.0) == samples


def test_patch_tint_is_zero_for_matching_water_and_large_for_a_disc() -> None:
    from generate import patch_tint
    water = np.full((200, 200, 3), (150, 120, 20), np.uint8)
    mask = ellipse_mask(200, (100, 100), 80, 80)
    assert patch_tint(water, water.copy(), mask, rim=11) < 1.0
    disc = water.copy()
    disc[mask > 0] = (60, 150, 200)                                       # tan disc
    assert patch_tint(water, disc, mask, rim=11) > 20.0


def test_harmonize_and_submerge_keeps_core_and_softens_silhouette_edge() -> None:
    from generate import harmonize_and_submerge
    water = np.full((200, 200, 3), (150, 110, 40), np.uint8)
    painted = np.full_like(water, (20, 30, 210))
    mask = ellipse_mask(200, (100, 100), 80, 120)
    out = harmonize_and_submerge(water, painted, mask, 0.2, 0.1)
    assert np.linalg.norm(out[100, 100].astype(float) - water[100, 100]) < np.linalg.norm(
        painted[100, 100].astype(float) - water[100, 100])
    assert np.linalg.norm(out[42, 100].astype(float) - water[42, 100]) < np.linalg.norm(
        painted[42, 100].astype(float) - water[42, 100])


def test_windows_are_well_formed_and_val_is_deterministic() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        make_dataset(Path(tmp) / "ds", n=3, missing=0)
        cfg = parse("--image_size", "128")
        samples = load_samples(Path(tmp) / "ds")
        val = SwimmerWindows(samples, cfg, train=False)
        a, b = val[0], val[0]
        assert a["pixels"].shape == (3, 128, 128) and a["mask"].shape == (1, 128, 128)
        assert -1.0 <= a["pixels"].min() and a["pixels"].max() <= 1.0
        assert (a["pixels"] == b["pixels"]).all() and (a["mask"] == b["mask"]).all()
        assert 0 < a["mask"].mean() < 0.5
        train = SwimmerWindows(samples, cfg, train=True)
        assert train[0]["pixels"].shape == (3, 128, 128)


def test_ellipse_mask_covers_its_centre_only() -> None:
    m = ellipse_mask(100, (50, 50), 20, 40)
    assert m[50, 50] == 255 and m[0, 0] == 0 and m.dtype == np.uint8


def test_canonical_swimmer_mask_has_connected_anatomy_and_two_legs() -> None:
    from masks import canonical_swimmer_mask
    mask = canonical_swimmer_mask(256, (128, 128), 180, 72)
    count, _, _, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8), 8)
    assert count == 2                                      # background + one complete person
    assert mask[128, 58] and mask[128, 145]                # head/torso
    assert mask[120, 210] and mask[139, 210]               # two separated trailing legs


def test_texture_cleanup_never_changes_water_outside_mask() -> None:
    from generate import clean_subject_texture
    rng = np.random.default_rng(4)
    image = rng.integers(0, 256, (120, 120, 3), dtype=np.uint8)
    mask = ellipse_mask(120, (60, 60), 45, 80)
    out = clean_subject_texture(image, mask)
    assert (out[mask == 0] == image[mask == 0]).all()


def test_water_spot_accepts_calm_water_and_rejects_glare() -> None:
    rng = np.random.default_rng(0)
    water = np.full((540, 960, 3), (150, 110, 40), np.uint8)       # BGR blue-ish
    x, y = find_water_spot(water, 100, rng)
    assert 0 < x < 960 and 0 < y < 540
    assert find_water_spot(np.full((540, 960, 3), 250, np.uint8), 100, rng) is None


def test_preview_keeps_frame_size() -> None:
    frame = np.zeros((1080, 1920, 3), np.uint8)
    assert make_preview(frame, (900, 500, 1000, 600), "#0 | H=100px").shape == frame.shape


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print("ok  ", t.__name__)
    print(f"{len(tests)} passed")
