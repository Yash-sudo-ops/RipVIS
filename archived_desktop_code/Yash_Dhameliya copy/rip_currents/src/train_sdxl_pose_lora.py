"""Train an SDXL LoRA for the pose-controlled swimmer generation pipeline.

Unlike ``train.py`` (which trains an inpainting UNet), this trains the four-channel
SDXL base UNet used by ``two_stage_sdxl_smoke.py``.  The OpenPose ControlNet remains
frozen and is applied at inference time.
"""

import argparse
import json
import math
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from diffusers import DDPMScheduler, StableDiffusionXLPipeline
from diffusers.training_utils import cast_training_params
from peft import LoraConfig
from peft.utils import get_peft_model_state_dict
from torch.utils.data import DataLoader

from config import Config
from data import SwimmerWindows, load_samples, split_samples
from quality import keep_best, quality_scores
from two_stage_sdxl_smoke import BASE_MODEL, NEGATIVE, PROMPT, cached_source


ATTN = ["to_q", "to_k", "to_v", "to_out.0"]
VAL_TIMESTEPS = (200, 500, 800)


def save_adapter(unet, path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    StableDiffusionXLPipeline.save_lora_weights(
        str(path), unet_lora_layers=get_peft_model_state_dict(unet))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--epochs", type=int, default=50)
    parser.add_argument("--rank", type=int, default=32)
    parser.add_argument("--lr", type=float, default=2e-5)
    parser.add_argument("--seed", type=int, default=3107)
    parser.add_argument("--eval-every-epochs", type=int, default=5)
    parser.add_argument("--val-samples", type=int, default=12)
    parser.add_argument("--image-size", type=int, default=512)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    args.output.mkdir(parents=True)

    if not (torch.cuda.is_available() and torch.cuda.is_bf16_supported()):
        raise RuntimeError("training requires a CUDA GPU with bfloat16 support")
    torch.manual_seed(args.seed)
    device, dtype = "cuda", torch.bfloat16

    cfg = Config(train_source="all", image_size=args.image_size, seed=args.seed,
                 val_samples=args.val_samples)
    train_samples, held_out = split_samples(load_samples(cfg.dataset_dir), cfg)
    scores = quality_scores(train_samples)
    before_quality = len(train_samples)
    train_samples = keep_best(train_samples, scores, cfg.quality_keep)
    val_samples = held_out[::max(1, len(held_out) // args.val_samples)][:args.val_samples]
    steps_per_epoch = math.ceil(len(train_samples) / cfg.batch_size)
    total_steps = args.epochs * steps_per_epoch
    metadata = {
        "base_model": BASE_MODEL,
        "prompt": PROMPT,
        "negative_prompt": NEGATIVE,
        "epochs": args.epochs,
        "steps_per_epoch": steps_per_epoch,
        "total_steps": total_steps,
        "train_source": "all",
        "train_before_quality": before_quality,
        "train_samples": len(train_samples),
        "held_out_samples": len(held_out),
        "validation_samples": len(val_samples),
        "rank": args.rank,
        "learning_rate": args.lr,
        "seed": args.seed,
        "mask_shape": cfg.mask_shape,
        "interaction_pad": cfg.interaction_pad,
        "training_submersion": {
            "core": cfg.training_core_submersion,
            "edge": cfg.training_edge_submersion,
            "band": cfg.training_band_submersion,
        },
        "train_files": [sample.image.name for sample in train_samples],
        "validation_files": [sample.image.name for sample in held_out],
    }
    (args.output / "config.json").write_text(json.dumps(metadata, indent=2))
    log_path = args.output / "log.txt"

    def log(message: str) -> None:
        print(message, flush=True)
        with log_path.open("a") as handle:
            handle.write(message + "\n")

    log(f"[data] {len(train_samples)} train / {len(held_out)} held out; "
        f"{args.epochs} epochs = {total_steps} steps")
    pipe = StableDiffusionXLPipeline.from_pretrained(
        cached_source(BASE_MODEL), torch_dtype=dtype, variant="fp16", use_safetensors=True)
    scheduler = DDPMScheduler.from_config(pipe.scheduler.config)

    pipe.text_encoder.to("cpu", torch.float32)
    pipe.text_encoder_2.to("cpu", torch.float32)
    with torch.no_grad():
        encoded = pipe.encode_prompt(PROMPT, device="cpu", num_images_per_prompt=1,
                                     do_classifier_free_guidance=False)
    prompt_embeds = encoded[0].to(device, dtype)
    pooled_embeds = encoded[2].to(device, dtype)
    pipe.text_encoder = None
    pipe.text_encoder_2 = None

    vae = pipe.vae.to(device, torch.float32).requires_grad_(False)
    vae.enable_slicing()
    unet = pipe.unet.requires_grad_(False)
    unet.add_adapter(LoraConfig(r=args.rank, lora_alpha=max(1, args.rank // 2),
                                init_lora_weights="gaussian", target_modules=ATTN))
    unet.to(device, dtype)
    cast_training_params(unet, dtype=torch.float32)
    unet.enable_gradient_checkpointing()
    unet.train()
    params = [parameter for parameter in unet.parameters() if parameter.requires_grad]
    optimizer = torch.optim.AdamW(params, lr=args.lr)
    warmup_steps = min(250, max(50, total_steps // 20))
    lr_schedule = torch.optim.lr_scheduler.LambdaLR(
        optimizer, lambda step: min(1.0, (step + 1) / warmup_steps))
    time_ids = torch.tensor([[args.image_size, args.image_size, 0, 0,
                              args.image_size, args.image_size]], device=device, dtype=dtype)

    def encode_batch(batch):
        pixels = batch["pixels"].to(device)
        with torch.no_grad():
            latents = vae.encode(pixels).latent_dist.sample() * vae.config.scaling_factor
        mask = F.interpolate(batch["mask"].to(device), size=latents.shape[-2:])
        return latents, mask

    def loss_for(latents, mask, noise, timesteps):
        noisy = scheduler.add_noise(latents, noise, timesteps).to(dtype)
        batch = latents.shape[0]
        with torch.autocast("cuda", dtype=dtype):
            prediction = unet(
                noisy, timesteps, encoder_hidden_states=prompt_embeds.expand(batch, -1, -1),
                added_cond_kwargs={"text_embeds": pooled_embeds.expand(batch, -1),
                                   "time_ids": time_ids.expand(batch, -1)}).sample
        target = (scheduler.get_velocity(latents, noise, timesteps)
                  if scheduler.config.prediction_type == "v_prediction" else noise)
        error = (prediction.float() - target.float()).square()
        weight = 1.0 + (cfg.masked_loss_weight - 1.0) * mask.float()
        return (error * weight).sum() / (weight.sum() * error.shape[1])

    val_latents = [encode_batch(batch) for batch in DataLoader(
        SwimmerWindows(val_samples, cfg, train=False), batch_size=1)]

    @torch.no_grad()
    def validate() -> float:
        unet.eval()
        generator = torch.Generator(device).manual_seed(1234)
        losses = []
        for latents, mask in val_latents:
            for timestep in VAL_TIMESTEPS:
                noise = torch.randn(latents.shape, generator=generator, device=device)
                timesteps = torch.full((1,), timestep, device=device, dtype=torch.long)
                losses.append(loss_for(latents, mask, noise, timesteps).item())
        unet.train()
        return float(np.mean(losses))

    loader = DataLoader(SwimmerWindows(train_samples, cfg, train=True), batch_size=cfg.batch_size,
                        shuffle=True, num_workers=cfg.num_workers, drop_last=False,
                        persistent_workers=cfg.num_workers > 0)
    history, best, best_epoch, global_step = [], float("inf"), 0, 0
    started = time.time()
    for epoch in range(1, args.epochs + 1):
        recent = []
        for batch in loader:
            global_step += 1
            latents, mask = encode_batch(batch)
            noise = torch.randn_like(latents)
            timesteps = torch.randint(0, scheduler.config.num_train_timesteps,
                                      (latents.shape[0],), device=device)
            loss = loss_for(latents, mask, noise, timesteps)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(params, 1.0)
            optimizer.step()
            lr_schedule.step()
            optimizer.zero_grad(set_to_none=True)
            recent.append(loss.item())
        log(f"[train] epoch {epoch}/{args.epochs} step {global_step}/{total_steps} "
            f"loss={np.mean(recent):.5f} elapsed={(time.time() - started) / 60:.1f}m "
            f"peak_vram={torch.cuda.max_memory_allocated() / 2**30:.1f}GB")
        if epoch % args.eval_every_epochs == 0 or epoch == args.epochs:
            val_loss = validate()
            if val_loss < best:
                best, best_epoch = val_loss, epoch
                save_adapter(unet, args.output / "lora")
                note = "saved best"
            else:
                note = f"best={best:.5f}@{best_epoch}"
            history.append({"epoch": epoch, "step": global_step,
                            "train_loss": round(float(np.mean(recent)), 6),
                            "val_loss": round(val_loss, 6), "best_epoch": best_epoch})
            (args.output / "metrics.json").write_text(json.dumps(history, indent=2))
            log(f"[eval] epoch {epoch}: val_loss={val_loss:.5f} {note}")

    save_adapter(unet, args.output / "lora_final")
    log(f"[done] best epoch={best_epoch} val_loss={best:.5f}; "
        f"best adapter={args.output / 'lora'}")


if __name__ == "__main__":
    main()
