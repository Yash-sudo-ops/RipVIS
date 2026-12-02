"""Every tunable parameter lives here. Each field is also a CLI flag (see main.py)."""

import argparse
import dataclasses
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DESKTOP = Path.home() / "Desktop"


@dataclass
class Config:
    # --- paths ---
    dataset_dir: Path = DESKTOP / "bulk_synthetic_dataset_1000-1"  # training set
    test_frames_dir: Path = DESKTOP / "Exploratory_Benchmark/RIP_CURRENT/data/ripvis_backgrounds"
    runs_dir: Path = ROOT / "runs"        # every run gets its own sub-folder here
    run_name: str = ""                    # optional label appended to the run folder name
    lora_path: str = ""                   # test: adapter folder; "" = newest train run

    # --- model ---
    base_model: str = "Sanster/PowerPaint-V1-stable-diffusion-inpainting"
    weights_variant: str = ""             # PowerPaint repository has no fp16 variant
    prompt: str = ("P_obj, photorealistic top-down drone photo of one complete adult freestyle swimmer, "
                   "horizontal and face-down in ocean water, full body visible, head connected to torso, "
                   "exactly two arms stroking and two straight legs trailing, dark fitted swimsuit, waist "
                   "and legs underwater beneath translucent ripples")
    negative_prompt: str = ("life jacket, life vest, flotation device, cropped body, cut off person, incomplete "
                            "human, malformed anatomy, missing limbs, extra limbs, fused limbs, disembodied "
                            "limb, blob, curled pose, standing, sitting, falling, jumping, diving through air, "
                            "dry body, cartoon, CGI, blurry, low quality, text, watermark")

    # --- training data ---
    image_size: int = 512                 # native PowerPaint / Stable Diffusion v1 resolution
    occupancy: float = 0.42               # swimmer's longest bbox side / window side
    jitter: float = 0.08                  # random window shift + zoom (train only)
    mask_pad: float = 1.1                 # ellipse mask size relative to the bbox
    augment: bool = True                  # random flip + 90-degree rotation (train only)
    recolor_prob: float = 1.0             # recolour vivid vest-like regions; avoid learning safety-vest bias
    train_source: str = "previews"        # "previews": only curator-approved samples; "all": every image
    quality_keep: float = 0.8             # train on the best fraction by swimmer visibility + sharpness
    max_train_samples: int = 0            # diagnostic cap after filtering; 0 uses the full split
    val_source: str = "groups"            # "groups": hold out val_fraction of the swimmers (no leakage)
                                          # "previews": hold out images that have a dataset preview
    val_fraction: float = 0.5             # share of swimmer groups held out ("groups" only)
    val_samples: int = 40                 # held-out windows used for the val loss
    mask_shape: str = "silhouette"        # "silhouette": source pose; "ellipse": legacy ablation
    silhouette_threshold: int = 18        # source/background RGB difference counted as foreground
    silhouette_dilate: float = 0.035      # grow silhouette by this fraction of its longest bbox side
    interaction_pad: float = 0.15         # extra binary canvas around swimmer for ripples/wake generation
    min_pose_elongation: float = 1.5      # reject curled/blob-like silhouettes; PCA length / width
    min_component_fraction: float = 0.75  # reject disconnected body fragments and scattered wake masks
    max_mask_border_fraction: float = 0.15 # reject people clipped by their source bounding box
    training_core_submersion: float = 0.12 # faint water texture across the whole swimmer target
    training_edge_submersion: float = 0.30 # stronger water occlusion around the silhouette boundary
    training_band_submersion: float = 0.42 # irregular water bands crossing torso/legs

    # --- training ---
    steps: int = 1500                     # optimizer steps
    batch_size: int = 1
    grad_accum: int = 1
    lr: float = 2e-5                    # preserve PowerPaint's pretrained human-anatomy prior
    warmup_steps: int = 50
    rank: int = 32
    lora_alpha: int = 16
    lora_targets: str = "attn"            # attention-only is less destructive on a small smoke dataset
    masked_loss_weight: float = 5.0        # focus learning on anatomy instead of dominant water pixels
    eval_every: int = 250
    patience: int = 4                     # eval rounds without improvement before stopping
    min_delta: float = 1e-4
    num_workers: int = 2
    seed: int = 0

    # --- testing / generation ---
    num_samples: int = 20                 # swimmers painted into RipVIS frames
    reference_samples: int = 12           # held-out people repainted next to the real ones (0 = off)
    reference_source: str = "val"         # "train" is only for an overfit sanity check
    strength: float = 1.0
    guidance: float = 7.0
    infer_steps: int = 40
    lora_scale: float = 0.2               # retain most of the base model's human-anatomy prior
    use_lora: bool = True                 # False = base-model baseline for A/B comparison
    use_ip_adapter: bool = False          # optional ablation; first smoke showed no meaningful improvement
    ip_adapter_scale: float = 0.55         # preserve pose without copying reference appearance
    max_vest_fraction: float = 0.08        # reject vivid vest-dominated samples (0 disables)
    cpu_offload: bool = True              # lower VRAM at the cost of speed
    test_scale: float = 1.0               # swimmer size multiplier at test time
    edge_margin: float = 0.15             # keep swimmers this far from the frame edge
    feather: float = 0.12                 # blend softness, fraction of swimmer size
    submersion_veil: float = 0.18         # original-water veil at silhouette edges; 0 disables it
    core_submersion_veil: float = 0.18    # visible water texture over the whole swimmer
    anatomy_candidates: int = 4           # generate and save every seed; never let COCO-YOLO discard one
    anatomy_detector: Path = ROOT / "yolo11n.pt"  # legacy CLI compatibility; no longer used for selection
    canonical_test_pose: bool = False      # use the same organic silhouette family as training
    canonical_aspect: float = 2.5          # full swimmer length / width
    canonical_scale: float = 1.25          # relative to the source swimmer's longest side


def add_args(parser: argparse.ArgumentParser) -> None:
    """One CLI flag per Config field, typed from its default value."""
    for f in dataclasses.fields(Config):
        flag, default = f"--{f.name}", f.default
        if isinstance(default, bool):
            parser.add_argument(flag, action=argparse.BooleanOptionalAction, default=default)
        else:
            parser.add_argument(flag, type=type(default), default=default)


def from_args(args: argparse.Namespace) -> Config:
    return Config(**{f.name: getattr(args, f.name) for f in dataclasses.fields(Config)})
