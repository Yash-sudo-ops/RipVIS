"""Pilot SDXL-inpaint LoRA training on visually approved real surface swimmers.

The target is always a real swimmer already interacting with real water.  The
conditioning image is the same crop with a broad central region masked, which
matches native inpainting at test time.  No ControlNet, OpenPose, skeleton map,
synthetic foreground composite, or generated training target is used.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn.functional as F
from diffusers import DDPMScheduler, StableDiffusionXLInpaintPipeline
from diffusers.training_utils import cast_training_params
from peft import LoraConfig
from peft.utils import get_peft_model_state_dict
from torch.utils.data import DataLoader, Dataset, WeightedRandomSampler

from curate_real_swimmers import source_group
from sdxl_native_inpaint_smoke import (ATTIRE_SWIMWEAR, GEN_SIZE, INPAINT_MODEL, cached_source,
                                       caption)


# Fallback only; build_desktop277_pairs.py writes one caption per image with the
# same template the generator uses. The old fallback said "no life jacket" while
# the images showed life jackets, and CLIP reads negation as the concept itself.
PROMPT = caption("nadir drone photo", ATTIRE_SWIMWEAR, "partial", "water_visibly_over_body")
ATTN = ["to_q", "to_k", "to_v", "to_out.0"]
VAL_TIMESTEPS = (200, 500, 800)


@dataclass(frozen=True)
class RealSample:
    path: Path
    group: str
    caption: str
    person_width: int
    person_height: int
    role: str = "core_real_drone"
    split: str | None = None
    mask_path: Path | None = None


def approved_samples(manifest_path: Path, decisions_path: Path,
                     captions_path: Path | None = None) -> list[RealSample]:
    manifest = json.loads(manifest_path.read_text())
    decisions = json.loads(decisions_path.read_text())
    captions = json.loads(captions_path.read_text()) if captions_path else {}
    by_name = {item["filename"]: item for item in manifest["items"]}
    samples = []
    for filename, approved in decisions.items():
        if not approved or filename not in by_name:
            continue
        path = Path(by_name[filename]["path"])
        if path.is_file():
            item = by_name[filename]
            samples.append(RealSample(
                path=path,
                # Recompute the conservative sequence key here.  Older audit
                # manifests stored one unique group per filename, which would
                # leak adjacent frames across train and validation.
                group=item.get("group") or source_group(filename),
                caption=captions.get(filename, PROMPT),
                person_width=max(1, int(item.get("person_width", item.get("width", 1)))),
                person_height=max(1, int(item.get("person_height", item.get("height", 1)))),
                role=item.get("role", "core_real_drone"),
                split=item.get("split"),
                mask_path=Path(item["mask_path"]) if item.get("mask_path") else None,
            ))
    return sorted(samples, key=lambda sample: sample.path.name)


def group_split(samples: list[RealSample], seed: int) -> tuple[list[RealSample], list[RealSample]]:
    if any(sample.split is not None for sample in samples):
        if any(sample.split not in {"train", "validation"} for sample in samples):
            raise ValueError("when explicit splits are present, every approved sample needs train or validation")
        train = [sample for sample in samples if sample.split == "train"]
        val = [sample for sample in samples if sample.split == "validation"]
        if not train or not val or {s.group for s in train} & {s.group for s in val}:
            raise ValueError("explicit split is empty or leaks a source group")
        return train, val
    groups = sorted({sample.group for sample in samples})
    if len(groups) < 2:
        raise ValueError("at least two independent source groups are required")
    # Hold out the whole group whose size is closest to 20% of the pilot.  This avoids
    # a misleading one-image validation set while retaining strict sequence separation.
    rng = np.random.default_rng(seed)
    tie_order = {group: rank for rank, group in enumerate(rng.permutation(groups))}
    counts = {group: sum(sample.group == group for sample in samples) for group in groups}
    target = max(1, round(len(samples) * 0.20))
    val_group = min(groups, key=lambda group: (abs(counts[group] - target), tie_order[group]))
    train = [sample for sample in samples if sample.group != val_group]
    val = [sample for sample in samples if sample.group == val_group]
    return train, val


def resize_preserving_aspect(
    image: np.ndarray, longest_side: int
) -> tuple[np.ndarray, float, tuple[int, int]]:
    """Resize without distortion, then pad to an SDXL-safe canvas.

    Canvases from build_desktop277_pairs.py are already GEN_SIZE squares and
    pass through unchanged. Padding uses edge replication, not reflection:
    reflecting a crop whose swimmer touches the border drew a mirrored copy of
    their arms or legs next to the mask and taught the model extra limbs.
    """
    height, width = image.shape[:2]
    scale = min(1.0, longest_side / max(height, width))
    resized_height = max(1, round(height * scale))
    resized_width = max(1, round(width * scale))
    resized = cv2.resize(image, (resized_width, resized_height),
                         interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    canvas_height = max(128, int(math.ceil(resized_height / 64)) * 64)
    canvas_width = max(128, int(math.ceil(resized_width / 64)) * 64)
    top = (canvas_height - resized_height) // 2
    bottom = canvas_height - resized_height - top
    left = (canvas_width - resized_width) // 2
    right = canvas_width - resized_width - left
    padded = cv2.copyMakeBorder(resized, top, bottom, left, right,
                                cv2.BORDER_REPLICATE)
    return padded, scale, (left, top)


def interaction_mask(height: int, width: int, person_width: float,
                     person_height: float, rng: np.random.Generator,
                     train: bool) -> np.ndarray:
    """Return a broad, non-anatomical mask tied to the real subject extent.

    The mask covers the complete annotated person plus 20--35 percent of local
    water on every side.  It is intentionally not a silhouette or pose map.
    """
    mask = np.zeros((height, width), np.uint8)
    if train:
        margin = float(rng.uniform(0.20, 0.35))
        angle = float(rng.uniform(-8, 8))
        jitter_x = float(rng.uniform(-0.035, 0.035) * person_width)
        jitter_y = float(rng.uniform(-0.035, 0.035) * person_height)
    else:
        margin = 0.275
        angle = 0.0
        jitter_x = jitter_y = 0.0
    centre = (round(width / 2 + jitter_x), round(height / 2 + jitter_y))
    # Extend the mask by ``margin`` of the person dimension on each side.  The
    # previous sqrt(2)-based radius expanded it by roughly 70--90% per side and
    # frequently clipped the mask against narrow crop boundaries.  A broad
    # ellipse does not need to cover the empty corners of the annotated box;
    # it only needs to contain the centred swimmer plus nearby interaction
    # water.  Keep a small guaranteed unmasked context border as well.
    axes = (max(12, round(person_width * (0.5 + margin))),
            max(12, round(person_height * (0.5 + margin))))
    axes = (min(axes[0], max(12, centre[0] - 8), max(12, width - centre[0] - 8)),
            min(axes[1], max(12, centre[1] - 8), max(12, height - centre[1] - 8)))
    cv2.ellipse(mask, centre, axes, angle, 0, 360, 255, -1)
    return mask


def load_sample_canvas(sample: RealSample, size: int, train: bool,
                       rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    original = cv2.imread(str(sample.path))
    if original is None:
        raise FileNotFoundError(sample.path)
    image, scale, (left, top) = resize_preserving_aspect(original, size)
    if sample.mask_path is None:
        mask = interaction_mask(*image.shape[:2], sample.person_width * scale,
                                sample.person_height * scale, rng, train)
    else:
        source_mask = cv2.imread(str(sample.mask_path), cv2.IMREAD_GRAYSCALE)
        if source_mask is None:
            raise FileNotFoundError(sample.mask_path)
        if source_mask.shape != original.shape[:2]:
            raise ValueError(f"image and mask dimensions differ: {sample.path}")
        resized_width = round(original.shape[1] * scale)
        resized_height = round(original.shape[0] * scale)
        mask = np.zeros(image.shape[:2], np.uint8)
        resized_mask = cv2.resize(source_mask, (resized_width, resized_height),
                                  interpolation=cv2.INTER_NEAREST)
        mask[top:top + resized_height, left:left + resized_width] = (
            resized_mask >= 128).astype(np.uint8) * 255
        if not np.any(mask == 255) or not np.any(mask == 0):
            raise ValueError(f"mask must have both repaint and context pixels: {sample.mask_path}")
    return image, mask


class RealInpaintWindows(Dataset):
    def __init__(self, samples: list[RealSample], size: int, train: bool, seed: int) -> None:
        self.samples, self.size, self.train, self.seed = samples, size, train, seed

    def __len__(self) -> int:
        return len(self.samples)

    def __getitem__(self, index: int) -> dict[str, torch.Tensor]:
        # The epoch/shuffle changes which sample is seen; augmentation is intentionally stochastic.
        rng = np.random.default_rng() if self.train else np.random.default_rng(self.seed + index)
        image, mask = load_sample_canvas(self.samples[index], self.size,
                                         self.train, rng)
        if self.train:
            if rng.random() < 0.5:
                image, mask = image[:, ::-1], mask[:, ::-1]
            turns = int(rng.integers(4))
            image, mask = np.rot90(image, turns), np.rot90(mask, turns)
        rgb = cv2.cvtColor(np.ascontiguousarray(image), cv2.COLOR_BGR2RGB)
        pixels = torch.from_numpy(rgb).permute(2, 0, 1).float() / 127.5 - 1.0
        mask_tensor = torch.from_numpy(np.ascontiguousarray(mask) > 0).float()[None]
        return {"pixels": pixels, "mask": mask_tensor,
                "caption": self.samples[index].caption}


def save_preview(samples: list[RealSample], output: Path, size: int) -> None:
    tiles = []
    for index, sample in enumerate(samples):
        image, mask = load_sample_canvas(sample, size, False,
                                         np.random.default_rng(index))
        masked = image.copy()
        masked[mask > 0] = 0
        pair = np.hstack((image, masked))
        scale = min(320 / pair.shape[1], 145 / pair.shape[0])
        pair = cv2.resize(pair, (max(1, round(pair.shape[1] * scale)),
                                 max(1, round(pair.shape[0] * scale))), interpolation=cv2.INTER_AREA)
        tile = np.full((160, 320, 3), 235, np.uint8)
        x, y = (320 - pair.shape[1]) // 2, (145 - pair.shape[0]) // 2
        tile[y:y + pair.shape[0], x:x + pair.shape[1]] = pair
        cv2.putText(tile, sample.path.name[:38], (4, 155), cv2.FONT_HERSHEY_SIMPLEX,
                    0.34, (255, 255, 255), 1, cv2.LINE_AA)
        tiles.append(tile)
    columns = 4
    blank = np.zeros_like(tiles[0])
    while len(tiles) % columns:
        tiles.append(blank)
    sheet = np.vstack([np.hstack(tiles[i:i + columns]) for i in range(0, len(tiles), columns)])
    cv2.imwrite(str(output / "approved_training_pairs.jpg"), sheet,
                [cv2.IMWRITE_JPEG_QUALITY, 95])

    mask_tiles = []
    for index, sample in enumerate(samples):
        image, mask = load_sample_canvas(sample, size, False,
                                         np.random.default_rng(index))
        overlay = image.copy()
        overlay[mask > 0] = (0.35 * overlay[mask > 0] +
                             0.65 * np.array([40, 40, 230])).astype(np.uint8)
        scale = min(320 / overlay.shape[1], 145 / overlay.shape[0])
        overlay = cv2.resize(overlay, (max(1, round(overlay.shape[1] * scale)),
                                       max(1, round(overlay.shape[0] * scale))),
                             interpolation=cv2.INTER_AREA)
        tile = np.full((160, 320, 3), 235, np.uint8)
        x, y = (320 - overlay.shape[1]) // 2, (145 - overlay.shape[0]) // 2
        tile[y:y + overlay.shape[0], x:x + overlay.shape[1]] = overlay
        cv2.putText(tile, sample.path.name[:38], (4, 155), cv2.FONT_HERSHEY_SIMPLEX,
                    0.34, (255, 255, 255), 1, cv2.LINE_AA)
        mask_tiles.append(tile)
    while len(mask_tiles) % columns:
        mask_tiles.append(blank)
    mask_sheet = np.vstack([np.hstack(mask_tiles[i:i + columns])
                            for i in range(0, len(mask_tiles), columns)])
    cv2.imwrite(str(output / "mask_preview.jpg"), mask_sheet,
                [cv2.IMWRITE_JPEG_QUALITY, 95])


@torch.no_grad()
def encode(vae, pixels: torch.Tensor, mask: torch.Tensor, device: str):
    pixels, mask = pixels.to(device), mask.to(device)
    both = torch.cat((pixels, pixels * (mask < 0.5)))
    latents = vae.encode(both).latent_dist.sample() * vae.config.scaling_factor
    image_latents, masked_latents = latents.chunk(2)
    return image_latents, masked_latents, F.interpolate(mask, size=image_latents.shape[-2:])


def save_adapter(unet, path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    adapter_names = list(getattr(unet, "peft_config", {}))
    if len(adapter_names) != 1:
        raise RuntimeError(f"expected one trainable LoRA adapter, found {adapter_names}")
    StableDiffusionXLInpaintPipeline.save_lora_weights(
        str(path), unet_lora_layers=get_peft_model_state_dict(
            unet, adapter_name=adapter_names[0]))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--decisions", type=Path, required=True)
    parser.add_argument("--captions", type=Path, default=None)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--steps", type=int, default=400)
    parser.add_argument("--rank", type=int, default=16)
    parser.add_argument("--init-lora", type=Path, default=None,
                        help="optional existing SDXL UNet LoRA weights to continue training. "
                             "Do not continue adapters trained before lora_alpha=rank: their "
                             "saved strength differs from how they were trained")
    parser.add_argument("--lr", type=float, default=1e-4,
                        help="the old 1e-5 barely moved the LoRA, so step 0 always stayed best")
    parser.add_argument("--image-size", type=int, default=GEN_SIZE,
                        help="must match the generator's 1024 px canvas")
    parser.add_argument("--seed", type=int, default=3107)
    parser.add_argument("--eval-every", type=int, default=100)
    parser.add_argument("--early-stop-patience", type=int, default=5)
    parser.add_argument("--early-stop-min-delta", type=float, default=0.0,
                        help="minimum validation-loss reduction counted as a real improvement; "
                             "5e-4 was larger than any change a few hundred steps could make")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--core-sampling-fraction", type=float, default=None,
                        help="fraction of training draws from approved real drone samples")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    args.output.mkdir(parents=True)

    if args.image_size != GEN_SIZE:
        print(f"[warning] --image-size {args.image_size} differs from the generator's "
              f"{GEN_SIZE} px canvas; the LoRA will be out of distribution at inference",
              flush=True)
    samples = approved_samples(args.manifest, args.decisions, args.captions)
    train_samples, val_samples = group_split(samples, args.seed)
    save_preview(samples, args.output, min(args.image_size, 512))
    config = {
        "base_model": INPAINT_MODEL,
        "prompt": PROMPT,
        "captions": {sample.path.name: sample.caption for sample in samples},
        "controlnet": None,
        "openpose": False,
        "training_target": "real swimmer interacting with real water",
        "approved_samples": len(samples),
        "train_samples": [sample.path.name for sample in train_samples],
        "train_groups": sorted({sample.group for sample in train_samples}),
        "validation_samples": [sample.path.name for sample in val_samples],
        "validation_groups": sorted({sample.group for sample in val_samples}),
        "steps": args.steps,
        "rank": args.rank,
        "lora_alpha": args.rank,
        "initial_lora": str(args.init_lora) if args.init_lora else None,
        "learning_rate": args.lr,
        "image_size": args.image_size,
        "seed": args.seed,
        "early_stop_patience": args.early_stop_patience,
        "early_stop_min_delta": args.early_stop_min_delta,
        "core_sampling_fraction": args.core_sampling_fraction,
    }
    (args.output / "config.json").write_text(json.dumps(config, indent=2))
    print(f"[data] {len(train_samples)} train / {len(val_samples)} validation; "
          f"groups {len(config['train_groups'])}/{len(config['validation_groups'])}", flush=True)
    if args.prepare_only:
        print(f"[data] preview saved in {args.output}", flush=True)
        return
    if not (torch.cuda.is_available() and torch.cuda.is_bf16_supported()):
        raise RuntimeError("training requires CUDA with bfloat16 support")

    torch.manual_seed(args.seed)
    device, dtype = "cuda", torch.bfloat16
    pipe = StableDiffusionXLInpaintPipeline.from_pretrained(
        cached_source(INPAINT_MODEL), torch_dtype=dtype, variant="fp16",
        use_safetensors=True, local_files_only=True)
    if args.init_lora:
        if not args.init_lora.is_file():
            raise FileNotFoundError(f"initial LoRA weights not found: {args.init_lora}")
        pipe.load_lora_weights(
            str(args.init_lora.parent), weight_name=args.init_lora.name,
            adapter_name="surface_swimmer")
    scheduler = DDPMScheduler.from_config(pipe.scheduler.config)
    pipe.text_encoder.to("cpu", torch.float32)
    pipe.text_encoder_2.to("cpu", torch.float32)
    prompt_conditioning = {}
    with torch.no_grad():
        for caption in sorted({sample.caption for sample in samples}):
            encoded = pipe.encode_prompt(caption, device="cpu", num_images_per_prompt=1,
                                         do_classifier_free_guidance=False)
            prompt_conditioning[caption] = (encoded[0].to(device, dtype),
                                            encoded[2].to(device, dtype))
    pipe.text_encoder = pipe.text_encoder_2 = None
    vae = pipe.vae.to(device, torch.float32).requires_grad_(False)
    vae.enable_slicing()
    unet = pipe.unet.requires_grad_(False)
    if args.init_lora:
        # Pipeline loading injects the saved PEFT modules. Freeze the SDXL base
        # again, then explicitly make only the loaded LoRA tensors trainable.
        for name, parameter in unet.named_parameters():
            if "lora_" in name:
                parameter.requires_grad_(True)
        loaded_ranks = {config.r for config in unet.peft_config.values()}
        if loaded_ranks != {args.rank}:
            raise ValueError(f"initial LoRA rank {loaded_ranks} does not match --rank {args.rank}")
        print(f"[init] continuing from {args.init_lora} rank={args.rank}", flush=True)
    else:
        # lora_alpha == rank gives an effective scale of 1.0. save_lora_weights()
        # does not store alpha, and loaders then assume alpha == rank, so any
        # other value makes generation apply a different strength than training.
        unet.add_adapter(LoraConfig(r=args.rank, lora_alpha=args.rank,
                                    init_lora_weights="gaussian", target_modules=ATTN))
    unet.to(device, dtype)
    cast_training_params(unet, dtype=torch.float32)
    unet.enable_gradient_checkpointing()
    unet.train()
    parameters = [parameter for parameter in unet.parameters() if parameter.requires_grad]
    optimizer = torch.optim.AdamW(parameters, lr=args.lr)
    warmup_steps = min(50, max(10, args.steps // 10))
    lr_scheduler = torch.optim.lr_scheduler.LambdaLR(
        optimizer, lambda step: min(1.0, (step + 1) / warmup_steps))
    size = args.image_size
    def loss_for(image_latents, masked_latents, mask_latents, noise, timesteps, caption):
        noisy = scheduler.add_noise(image_latents, noise, timesteps)
        model_input = torch.cat((noisy, mask_latents, masked_latents), dim=1).to(dtype)
        batch = image_latents.shape[0]
        height, width = image_latents.shape[-2] * 8, image_latents.shape[-1] * 8
        time_ids = torch.tensor([[height, width, 0, 0, height, width]],
                                device=device, dtype=dtype)
        prompt_embeds, pooled_embeds = prompt_conditioning[caption]
        with torch.autocast("cuda", dtype=dtype):
            prediction = unet(
                model_input, timesteps,
                encoder_hidden_states=prompt_embeds.expand(batch, -1, -1),
                added_cond_kwargs={"text_embeds": pooled_embeds.expand(batch, -1),
                                   "time_ids": time_ids.expand(batch, -1)},
            ).sample
        target = (scheduler.get_velocity(image_latents, noise, timesteps)
                  if scheduler.config.prediction_type == "v_prediction" else noise)
        error = (prediction.float() - target.float()).square()
        # The rectangular canvas is genuine source imagery, but the task is specifically
        # to reconstruct the masked person/water interaction region.
        weight = 0.03 + 0.97 * mask_latents.float()
        return (error * weight).sum() / (weight.sum() * error.shape[1])

    val_latents = [(encode(vae, batch["pixels"], batch["mask"], device),
                    batch["caption"][0])
                   for batch in DataLoader(RealInpaintWindows(
                       val_samples, size, False, args.seed), batch_size=1)]

    @torch.no_grad()
    def validate() -> float:
        unet.eval()
        generator = torch.Generator(device).manual_seed(1234)
        losses = []
        for latent_tuple, caption in val_latents:
            image_latents, masked_latents, mask_latents = latent_tuple
            for timestep in VAL_TIMESTEPS:
                noise = torch.randn(image_latents.shape, generator=generator, device=device)
                timesteps = torch.full((1,), timestep, device=device, dtype=torch.long)
                losses.append(loss_for(image_latents, masked_latents, mask_latents,
                                       noise, timesteps, caption).item())
        unet.train()
        return float(np.mean(losses))

    sampler = None
    if args.core_sampling_fraction is not None:
        fraction = args.core_sampling_fraction
        if not 0 < fraction < 1:
            raise ValueError("--core-sampling-fraction must be strictly between 0 and 1")
        core_count = sum(sample.role == "core_real_drone" for sample in train_samples)
        aux_count = len(train_samples) - core_count
        if not core_count or not aux_count:
            raise ValueError("balanced sampling needs both core and auxiliary samples")
        weights = [fraction / core_count if sample.role == "core_real_drone"
                   else (1 - fraction) / aux_count for sample in train_samples]
        sampler = WeightedRandomSampler(
            weights, num_samples=len(train_samples), replacement=True,
            generator=torch.Generator().manual_seed(args.seed))
    loader = DataLoader(RealInpaintWindows(train_samples, size, True, args.seed),
                        batch_size=1, shuffle=sampler is None, sampler=sampler, num_workers=2,
                        persistent_workers=True)
    iterator = iter(loader)
    best, best_step, history, recent = math.inf, 0, [], []
    started = time.time()
    log_path = args.output / "log.txt"

    def log(message: str) -> None:
        print(message, flush=True)
        with log_path.open("a") as handle:
            handle.write(message + "\n")

    # A continuation run must be allowed to keep its starting adapter. Without
    # this baseline, the first (possibly worse) update would be mislabeled as
    # the best checkpoint simply because no earlier validation was recorded.
    if args.init_lora:
        best = validate()
        save_adapter(unet, args.output / "lora")
        history.append({"step": 0, "val_loss": round(best, 6),
                        "best_step": 0, "best_val_loss": round(best, 6)})
        (args.output / "metrics.json").write_text(json.dumps(history, indent=2))
        log(f"[eval] step 0: val_loss={best:.5f} best={best:.5f}@0")

    for step in range(1, args.steps + 1):
        try:
            batch = next(iterator)
        except StopIteration:
            iterator = iter(loader)
            batch = next(iterator)
        image_latents, masked_latents, mask_latents = encode(
            vae, batch["pixels"], batch["mask"], device)
        noise = torch.randn_like(image_latents)
        timesteps = torch.randint(0, scheduler.config.num_train_timesteps,
                                  (image_latents.shape[0],), device=device)
        loss = loss_for(image_latents, masked_latents, mask_latents, noise, timesteps,
                        batch["caption"][0])
        loss.backward()
        torch.nn.utils.clip_grad_norm_(parameters, 1.0)
        optimizer.step()
        lr_scheduler.step()
        optimizer.zero_grad(set_to_none=True)
        recent.append(loss.item())
        if step % 25 == 0:
            log(f"[train] step {step}/{args.steps} loss={np.mean(recent):.5f} "
                f"elapsed={(time.time() - started) / 60:.1f}m "
                f"peak_vram={torch.cuda.max_memory_allocated() / 2**30:.1f}GB")
            recent.clear()
        if step % args.eval_every == 0 or step == args.steps:
            val_loss = validate()
            save_adapter(unet, args.output / "checkpoints" / f"step_{step:06d}")
            if val_loss < best - args.early_stop_min_delta:
                best, best_step = val_loss, step
                save_adapter(unet, args.output / "lora")
            history.append({"step": step, "val_loss": round(val_loss, 6),
                            "best_step": best_step, "best_val_loss": round(best, 6)})
            (args.output / "metrics.json").write_text(json.dumps(history, indent=2))
            log(f"[eval] step {step}: val_loss={val_loss:.5f} best={best:.5f}@{best_step}")
            evaluations_without_improvement = sum(
                item["step"] > best_step for item in history)
            if evaluations_without_improvement >= args.early_stop_patience:
                log(f"[early-stop] no validation improvement for "
                    f"{evaluations_without_improvement} evaluations")
                break
    log(f"[done] best adapter={args.output / 'lora'}")


if __name__ == "__main__":
    main()