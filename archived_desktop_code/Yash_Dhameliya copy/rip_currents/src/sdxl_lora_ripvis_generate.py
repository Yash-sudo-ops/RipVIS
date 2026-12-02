"""Generate partially submerged swimmers in RipVIS water with SDXL + the trained LoRA.

SDXL base (the model the LoRA was trained on) runs img2img on a RipVIS water window.
During denoising, latents outside a broad, soft, non-anatomical region are reset to the
noised real water at every step (latent inpainting), so the swimmer, its ripples and its
wake are all synthesized by diffusion while the surrounding RipVIS water stays real.
No person crop, cutout, silhouette, or pose map is ever pasted.
"""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch
from diffusers import StableDiffusionXLImg2ImgPipeline, UniPCMultistepScheduler
from PIL import Image

from config import Config
from placement import find_water_spot
from sdxl_no_pose_smoke import cached_source, BASE_MODEL

PROMPT = ("photorealistic nadir drone photo of one adult full-body swimmer, prone swimming pose, complete "
          "connected torso, exactly two natural arms and two complete separated legs, correct shoulders "
          "elbows hips knees ankles, fitted dark swimwear, ocean water, back and shoulders at the surface, "
          "water ripples crossing the body, hips and legs beneath the surface seen through translucent water")
TRAIN_PROMPT = ("photorealistic nadir drone photo of one adult full-body swimmer, prone face submerged looking "
                "down, swimming pose, complete connected torso, exactly two natural arms and two complete "
                "separated legs, correct shoulders elbows hips knees ankles, fitted swimwear, bare arms and "
                "lower legs, ocean water")
PARTIAL_PROMPT = ("photorealistic nadir drone photo of one adult full-body swimmer in ocean water, prone swimming "
                  "pose, complete connected body with head, two arms and two legs, fitted swimwear, the swimmer "
                  "is half submerged: head, shoulders and arms break the surface while torso and legs are just "
                  "beneath rippling water, blurred and refracted, small waves crossing the body")
NEGATIVE = ("life jacket, flotation device, fully underwater, floating above water, dry body on water, pasted "
            "cutout, backstroke, curled body, standing, sitting, cropped, missing limb, extra limb, fused legs, "
            "disconnected body, malformed anatomy, duplicate person, doll, CGI, illustration, text")


def soft_region(size: int, rng: np.random.Generator, shrink: float = 1.0) -> np.ndarray:
    """Broad soft water region (float 0..1). It carries no body shape."""
    mask = np.zeros((size, size), np.uint8)
    angle = float(rng.uniform(-35, 35))
    axes = (round(size * rng.uniform(0.34, 0.40) * shrink), round(size * rng.uniform(0.24, 0.29) * shrink))
    cv2.ellipse(mask, (size // 2, size // 2), axes, angle, 0, 360, 255, -1)
    return cv2.GaussianBlur(mask.astype(np.float32) / 255.0, (0, 0), size * 0.06)


def load_pipe(lora_dir: Path, scale: float):
    pipe = StableDiffusionXLImg2ImgPipeline.from_pretrained(
        cached_source(BASE_MODEL), torch_dtype=torch.float16, variant="fp16",
        use_safetensors=True, local_files_only=True)
    pipe.scheduler = UniPCMultistepScheduler.from_config(pipe.scheduler.config)
    pipe.load_lora_weights(str(lora_dir), weight_name="pytorch_lora_weights.safetensors",
                           adapter_name="swimmer")
    pipe.set_adapters(["swimmer"], [scale])
    pipe.enable_model_cpu_offload()
    pipe.vae.enable_slicing()
    return pipe


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--lora-dir", type=Path, required=True)
    ap.add_argument("--lora-scale", type=float, default=0.8)
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--seed", type=int, default=4242)
    ap.add_argument("--steps", type=int, default=40)
    ap.add_argument("--strength", type=float, default=0.95)
    ap.add_argument("--region-scale", type=float, default=1.0)
    ap.add_argument("--gen-size", type=int, default=1024)
    ap.add_argument("--prompt-style", choices=["train", "submerged", "partial"], default="train")
    ap.add_argument("--guidance", type=float, default=6.5)
    ap.add_argument("--swimmer-length", type=int, default=110)
    args = ap.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    for sub in ("images", "crops"):
        (args.output / sub).mkdir(parents=True)

    cfg = Config()
    frames = sorted(p for p in cfg.test_frames_dir.glob("*") if p.suffix.lower() in {".jpg", ".png", ".jpeg"})
    rng = np.random.default_rng(args.seed)
    pipe = load_pipe(args.lora_dir, args.lora_scale)
    gen_size, records = args.gen_size, []
    prompt = {"train": TRAIN_PROMPT, "submerged": PROMPT, "partial": PARTIAL_PROMPT}[args.prompt_style]

    for i in range(args.n):
        frame_path = frames[(i * 7) % len(frames)]
        frame = cv2.imread(str(frame_path))
        spot = find_water_spot(frame, args.swimmer_length, rng, cfg.edge_margin)
        if spot is None:
            print(f"[skip {i}] no calm-water spot in {frame_path.name}", flush=True)
            continue
        cx, cy = spot
        side = round(args.swimmer_length / cfg.occupancy)
        h, w = frame.shape[:2]
        x0, y0 = int(np.clip(cx - side // 2, 0, w - side)), int(np.clip(cy - side // 2, 0, h - side))
        window = frame[y0:y0 + side, x0:x0 + side]
        source = cv2.resize(window, (gen_size, gen_size), interpolation=cv2.INTER_CUBIC)
        region = soft_region(gen_size, rng, args.region_scale)
        latent_mask = torch.from_numpy(cv2.resize(region, (gen_size // 8,) * 2, interpolation=cv2.INTER_AREA))
        seed = args.seed + i * 10007

        state = {}

        def keep_real_water(pipe_, step, t, kw):
            """Latent inpainting: outside the region, reset to the noised real water."""
            lat = kw["latents"]
            if "init" not in state:
                img = pipe_.image_processor.preprocess(Image.fromarray(cv2.cvtColor(source, cv2.COLOR_BGR2RGB)))
                with torch.no_grad():
                    pipe_.vae.to(torch.float32)
                    init = pipe_.vae.encode(img.to(pipe_.vae.device, torch.float32)).latent_dist.mean
                    pipe_.vae.to(torch.float16)
                state["init"] = (init * pipe_.vae.config.scaling_factor).to(lat.device, lat.dtype)
                state["noise"] = torch.randn(state["init"].shape, generator=torch.Generator("cpu").manual_seed(seed + 1)
                                             ).to(lat.device, lat.dtype)
                state["mask"] = latent_mask.to(lat.device, lat.dtype)[None, None]
            ts = pipe_.scheduler.timesteps
            if step + 1 < len(ts):
                ref = pipe_.scheduler.add_noise(state["init"], state["noise"], ts[step + 1:step + 2])
            else:
                ref = state["init"]
            kw["latents"] = state["mask"] * lat + (1 - state["mask"]) * ref
            return kw

        out = pipe(prompt=prompt, negative_prompt=NEGATIVE,
                   image=Image.fromarray(cv2.cvtColor(source, cv2.COLOR_BGR2RGB)),
                   strength=args.strength, guidance_scale=args.guidance, num_inference_steps=args.steps,
                   generator=torch.Generator("cpu").manual_seed(seed),
                   callback_on_step_end=keep_real_water,
                   callback_on_step_end_tensor_inputs=["latents"]).images[0]
        gen = cv2.cvtColor(np.asarray(out), cv2.COLOR_RGB2BGR)
        gen = cv2.resize(gen, (side, side), interpolation=cv2.INTER_AREA)
        alpha = cv2.resize(region, (side, side), interpolation=cv2.INTER_AREA)[..., None]
        # Restore exact RipVIS water outside the soft edit region (standard inpaint compositing).
        blended = (gen * alpha + window * (1 - alpha)).astype(np.uint8)
        result = frame.copy()
        result[y0:y0 + side, x0:x0 + side] = blended
        cv2.imwrite(str(args.output / "images" / f"sample_{i:02d}.jpg"), result, [cv2.IMWRITE_JPEG_QUALITY, 95])
        pad = side // 2
        crop = result[max(0, y0 - pad // 2):y0 + side + pad // 2, max(0, x0 - pad // 2):x0 + side + pad // 2]
        cv2.imwrite(str(args.output / "crops" / f"sample_{i:02d}.jpg"), cv2.resize(crop, (768, 768)),
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        records.append({"sample": i, "frame": frame_path.name, "center": [cx, cy], "seed": seed})
        print(f"[sample {i}] {frame_path.name} seed={seed}", flush=True)

    (args.output / "manifest.json").write_text(json.dumps({
        "pipeline": "SDXL base img2img + LoRA, latent inpainting with broad non-anatomical region",
        "lora": str(args.lora_dir), "lora_scale": args.lora_scale, "strength": args.strength,
        "prompt": prompt, "gen_size": gen_size, "negative_prompt": NEGATIVE, "samples": records}, indent=2))


if __name__ == "__main__":
    main()
