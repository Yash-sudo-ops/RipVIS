"""LoRA fine-tuning of the SDXL inpainting UNet on swimmer windows from the bulk dataset."""

import itertools
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from diffusers import DDPMScheduler, StableDiffusionXLInpaintPipeline
from diffusers.training_utils import cast_training_params
from peft import LoraConfig
from peft.utils import get_peft_model_state_dict
from torch.utils.data import DataLoader

from config import Config
from data import SwimmerWindows, load_samples, split_samples
from model import expand_powerpaint_task_tokens, load_pipeline
from quality import keep_best, quality_scores
from runs import Run

ATTN = ["to_q", "to_k", "to_v", "to_out.0"]
LORA_TARGETS = {"attn": ATTN, "attn_ff": ATTN + ["ff.net.0.proj", "ff.net.2", "proj_in", "proj_out"]}
VAL_TIMESTEPS = (150, 400, 650, 900)


@torch.no_grad()
def encode(vae, pixels: torch.Tensor, mask: torch.Tensor, device: str):
    """Latents of the full window and of the window with the mask region blanked out."""
    pixels, mask = pixels.to(device), mask.to(device)
    both = torch.cat([pixels, pixels * (mask < 0.5)])
    latents = vae.encode(both).latent_dist.sample() * vae.config.scaling_factor
    image_lat, masked_lat = latents.chunk(2)
    return image_lat, masked_lat, F.interpolate(mask, size=image_lat.shape[-2:])


def save_adapter(unet, path: Path) -> None:
    # Keep PEFT's own key names: diffusers' convert_state_dict_to_diffusers renames the attention
    # weights to "lora.down/up", which load_lora_weights then silently ignores (560 of 722 modules).
    path.mkdir(parents=True, exist_ok=True)
    StableDiffusionXLInpaintPipeline.save_lora_weights(
        str(path), unet_lora_layers=get_peft_model_state_dict(unet))


def train(cfg: Config, run: Run) -> Path:
    """Fine-tune and return the folder holding the best adapter."""
    if not (torch.cuda.is_available() and torch.cuda.is_bf16_supported()):
        raise RuntimeError("training needs a CUDA GPU with bfloat16 support")
    device, dtype = "cuda", torch.bfloat16
    torch.manual_seed(cfg.seed)

    train_s, held_out = split_samples(load_samples(cfg.dataset_dir), cfg)
    if not train_s or not held_out:
        raise ValueError(f"empty train/validation split: {len(train_s)} train, {len(held_out)} held out")
    scores = quality_scores(train_s)
    run.save_json("quality.json", {s.image.name: round(sc, 3) for s, sc in zip(train_s, scores)})
    n_before, train_s = len(train_s), keep_best(train_s, scores, cfg.quality_keep)
    if cfg.max_train_samples > 0:
        train_s = train_s[:cfg.max_train_samples]
    run.log(f"[train] source={cfg.train_source}, mask={cfg.mask_shape}; quality filter kept "
            f"{len(train_s)} of {n_before} (dropped the least visible / blurriest)")
    val_s = held_out[::max(1, len(held_out) // cfg.val_samples)][:cfg.val_samples]   # subset used for val loss
    run.save_json("split.json", {"train": [s.image.name for s in train_s],
                                 "val": [s.image.name for s in held_out],
                                 "val_loss_subset": [s.image.name for s in val_s]})
    shared = len({s.group for s in train_s} & {s.group for s in held_out})
    run.log(f"[train] {len(train_s)} train / {len(held_out)} held out ({len(val_s)} used for val loss; "
            f"{shared} swimmer groups shared with train) | {cfg.steps} steps | "
            f"batch {cfg.batch_size}x{cfg.grad_accum} | lr {cfg.lr} | rank {cfg.rank} | {cfg.image_size}px")

    pipe = load_pipeline(cfg, dtype)
    scheduler = DDPMScheduler.from_config(pipe.scheduler.config)

    # One fixed caption: embed it once on the CPU, then drop the text encoder(s).
    pipe.text_encoder.to("cpu", torch.float32)
    is_sdxl = getattr(pipe, "text_encoder_2", None) is not None
    if is_sdxl:
        pipe.text_encoder_2.to("cpu", torch.float32)
    with torch.no_grad():
        encoded = pipe.encode_prompt(
            expand_powerpaint_task_tokens(cfg.prompt), device="cpu", num_images_per_prompt=1,
            do_classifier_free_guidance=False)
    embeds = encoded[0].to(device, dtype)
    pooled = encoded[2].to(device, dtype) if is_sdxl else None
    pipe.text_encoder = None
    if is_sdxl:
        pipe.text_encoder_2 = None

    vae = pipe.vae.to(device, torch.float32).requires_grad_(False)   # SDXL's VAE is unstable in fp16
    vae.enable_slicing()
    unet = pipe.unet.requires_grad_(False)
    unet.add_adapter(LoraConfig(r=cfg.rank, lora_alpha=cfg.lora_alpha, init_lora_weights="gaussian",
                                target_modules=LORA_TARGETS[cfg.lora_targets]))
    unet.to(device, dtype)
    cast_training_params(unet, dtype=torch.float32)
    unet.enable_gradient_checkpointing()
    unet.train()
    params = [p for p in unet.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(params, lr=cfg.lr)
    warmup = torch.optim.lr_scheduler.LambdaLR(optimizer, lambda s: min(1.0, (s + 1) / max(1, cfg.warmup_steps)))
    size = cfg.image_size
    time_ids = (torch.tensor([[size, size, 0, 0, size, size]], device=device, dtype=dtype)
                if is_sdxl else None)

    def denoise_loss(image_lat, masked_lat, mask_lat, noise, t):
        noisy = scheduler.add_noise(image_lat, noise, t)
        x = torch.cat([noisy, mask_lat, masked_lat], dim=1).to(dtype)
        b = x.shape[0]
        with torch.autocast("cuda", dtype=dtype):
            kwargs = ({"added_cond_kwargs": {"text_embeds": pooled.expand(b, -1),
                                               "time_ids": time_ids.expand(b, -1)}}
                      if is_sdxl else {})
            pred = unet(x, t, encoder_hidden_states=embeds.expand(b, -1, -1), **kwargs).sample
        if scheduler.config.prediction_type == "v_prediction":
            target = scheduler.get_velocity(image_lat, noise, t)
        else:
            target = noise
        error = (pred.float() - target.float()).square()
        # The swimmer is a small fraction of the window. Without this weighting, validation can
        # improve mostly by modelling water while anatomy remains an under-trained blob.
        weight = 1.0 + (cfg.masked_loss_weight - 1.0) * mask_lat.float()
        return (error * weight).sum() / (weight.sum() * error.shape[1])

    val_latents = [encode(vae, b["pixels"], b["mask"], device)
                   for b in DataLoader(SwimmerWindows(val_s, cfg, train=False), batch_size=1)]

    # The same measurement on training windows: val loss minus this is the overfitting gap.
    fit_s = train_s[::max(1, len(train_s) // cfg.val_samples)][:cfg.val_samples]
    fit_latents = [encode(vae, b["pixels"], b["mask"], device)
                   for b in DataLoader(SwimmerWindows(fit_s, cfg, train=False), batch_size=1)]

    @torch.no_grad()
    def validate(latents) -> float:
        """Same noise and timesteps every time, so losses are comparable across evals."""
        unet.eval()
        gen = torch.Generator(device).manual_seed(1234)
        losses = []
        for image_lat, masked_lat, mask_lat in latents:
            for ts in VAL_TIMESTEPS:
                noise = torch.randn(image_lat.shape, generator=gen, device=device)
                t = torch.full((1,), ts, device=device, dtype=torch.long)
                losses.append(denoise_loss(image_lat, masked_lat, mask_lat, noise, t).item())
        unet.train()
        return float(np.mean(losses))

    loader = DataLoader(SwimmerWindows(train_s, cfg, train=True), batch_size=cfg.batch_size, shuffle=True,
                        num_workers=cfg.num_workers, drop_last=True, persistent_workers=cfg.num_workers > 0)
    batches = (b for _ in itertools.count() for b in loader)

    lora_dir = run.path / "lora"
    history, recent = [], []
    best, best_step, stale, started = float("inf"), 0, 0, time.time()
    for step in range(1, cfg.steps + 1):
        for _ in range(cfg.grad_accum):
            b = next(batches)
            image_lat, masked_lat, mask_lat = encode(vae, b["pixels"], b["mask"], device)
            noise = torch.randn_like(image_lat)
            t = torch.randint(0, scheduler.config.num_train_timesteps, (image_lat.shape[0],), device=device)
            loss = denoise_loss(image_lat, masked_lat, mask_lat, noise, t)
            (loss / cfg.grad_accum).backward()
            recent.append(loss.item())
        torch.nn.utils.clip_grad_norm_(params, 1.0)
        optimizer.step()
        warmup.step()
        optimizer.zero_grad(set_to_none=True)

        if step % 25 == 0:
            run.log(f"[train] step {step}/{cfg.steps} loss={np.mean(recent):.4f} "
                    f"{(time.time() - started) / step:.2f}s/step | peak VRAM {torch.cuda.max_memory_allocated() / 2**30:.1f}GB")
            recent.clear()
        if step % cfg.eval_every == 0 or step == cfg.steps:
            val, fit = validate(val_latents), validate(fit_latents)
            if val < best - cfg.min_delta:
                best, best_step, stale = val, step, 0
                save_adapter(unet, lora_dir)
                note = "saved (best)"
            else:
                stale += 1
                note = f"no improvement ({stale}/{cfg.patience})"
            history.append({"step": step, "val_loss": round(val, 5), "train_loss": round(fit, 5),
                            "gap": round(val - fit, 5), "best_val_loss": round(best, 5), "best_step": best_step})
            run.save_json("metrics.json", history)
            run.log(f"[train] step {step}: val_loss={val:.5f} train_loss={fit:.5f} gap={val - fit:+.5f} "
                    f"best={best:.5f}@{best_step} {note}")
            if cfg.patience and stale >= cfg.patience:
                run.log("[train] early stop")
                break

    if best_step == 0:                    # validation never improved (e.g. NaN): keep the final weights
        save_adapter(unet, lora_dir)
    run.log(f"[train] done. best val_loss={best:.5f} at step {best_step}; adapter in {lora_dir}")
    return lora_dir
