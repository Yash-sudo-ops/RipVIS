"""Generate RipVIS swimmers with SDXL inpaint + pose ControlNet + saved LoRA."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch
from diffusers import (ControlNetModel, EulerAncestralDiscreteScheduler,
                       StableDiffusionXLControlNetInpaintPipeline)
from huggingface_hub import try_to_load_from_cache
from PIL import Image

from config import Config
from generate import candidate_contact_sheet
from masks import interaction_mask
from placement import find_water_spot
from pose_control import swimmer_controls
from preview import make_preview


BASE = "diffusers/stable-diffusion-xl-1.0-inpainting-0.1"
CONTROLNET = "xinsir/controlnet-openpose-sdxl-1.0"
POSES = (
    ("freestyle_left", -18.0, "freestyle, left arm above water, right arm underwater"),
    ("freestyle_right", 23.0, "freestyle, right arm above water, left arm underwater"),
    ("breaststroke", -8.0, "breaststroke, surface arms, underwater frog-kick legs"),
    ("streamline", 29.0, "streamline glide, forward arms, separated underwater legs"),
)
NEGATIVE = ("life jacket, raft, float, dry body, pasted, standing, sitting, cropped, "
            "missing limbs, extra limbs, fused limbs, malformed, duplicate, circle, rings, "
            "brown patch, halo, CGI, illustration, blur, noise")


def cache(repo: str, marker: str) -> str:
    found = try_to_load_from_cache(repo, marker)
    if not isinstance(found, str):
        raise FileNotFoundError(f"missing cached model: {repo}")
    return str(Path(found).parent)


def load_pipe(lora: Path, lora_scale: float):
    control = ControlNetModel.from_pretrained(
        cache(CONTROLNET, "config.json"), torch_dtype=torch.float16,
        use_safetensors=True, local_files_only=True, low_cpu_mem_usage=True)
    pipe = StableDiffusionXLControlNetInpaintPipeline.from_pretrained(
        cache(BASE, "model_index.json"), controlnet=control,
        torch_dtype=torch.float16, variant="fp16", use_safetensors=True,
        local_files_only=True)
    pipe.scheduler = EulerAncestralDiscreteScheduler.from_config(pipe.scheduler.config)
    pipe.load_lora_weights(str(lora), weight_name="pytorch_lora_weights.safetensors",
                           adapter_name="swimmer")
    pipe.set_adapters(["swimmer"], [lora_scale])
    pipe.enable_model_cpu_offload()
    pipe.vae.enable_slicing()
    return pipe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--lora", type=Path, required=True)
    ap.add_argument("--count", type=int, default=4)
    ap.add_argument("--seed", type=int, default=108126)
    ap.add_argument("--steps", type=int, default=40)
    ap.add_argument("--strength", type=float, default=0.82)
    ap.add_argument("--lora-scale", type=float, default=0.35)
    ap.add_argument("--control-scale", type=float, default=1.0)
    ap.add_argument("--swimmer-length", type=int, default=92)
    args = ap.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    for name in ("images", "previews", "native_outputs", "controls", "masks"):
        (args.output / name).mkdir(parents=True, exist_ok=True)

    cfg = Config()
    frames = sorted(p for p in cfg.test_frames_dir.glob("*")
                    if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
    pipe = load_pipe(args.lora, args.lora_scale)
    rng = np.random.default_rng(args.seed)
    size = 1024
    sheet, records = [], []

    for i in range(args.count):
        frame_path = frames[i % len(frames)]
        frame = cv2.imread(str(frame_path))
        length = round(args.swimmer_length * (0.94 + 0.03 * i))
        cx, cy = find_water_spot(frame, length, rng, cfg.edge_margin)
        side = round(length / cfg.occupancy)
        h, w = frame.shape[:2]
        x0 = int(np.clip(cx - side // 2, 0, w - side))
        y0 = int(np.clip(cy - side // 2, 0, h - side))
        window = frame[y0:y0 + side, x0:x0 + side]
        source = cv2.resize(window, (size, size), interpolation=cv2.INTER_CUBIC)

        pose_name, angle, pose_text = POSES[i % len(POSES)]
        pose, subject, _, _ = swimmer_controls(size, pose_name, angle, 0.10)
        mask = interaction_mask(subject, 0.14)
        seed = args.seed + i * 10007
        prompt = ("Nadir drone photo, one adult swimmer, complete connected anatomy, two arms, two legs, "
                  f"{pose_text}, head and upper back above surface, hips and legs clearly visible underwater, "
                  "irregular translucent water crosses torso and limbs, natural refraction, no life jacket")

        cv2.imwrite(str(args.output / "controls" / f"candidate_{i:02d}.png"),
                    cv2.cvtColor(pose, cv2.COLOR_RGB2BGR))
        cv2.imwrite(str(args.output / "masks" / f"candidate_{i:02d}.png"), mask)
        generated_pil = pipe(
            prompt=prompt, negative_prompt=NEGATIVE,
            image=Image.fromarray(cv2.cvtColor(source, cv2.COLOR_BGR2RGB)),
            mask_image=Image.fromarray(mask), control_image=Image.fromarray(pose),
            strength=args.strength, guidance_scale=6.0,
            controlnet_conditioning_scale=args.control_scale,
            control_guidance_start=0.0, control_guidance_end=0.9,
            num_inference_steps=args.steps,
            generator=torch.Generator("cpu").manual_seed(seed)).images[0]
        generated = cv2.cvtColor(np.asarray(generated_pil), cv2.COLOR_RGB2BGR)
        cv2.imwrite(str(args.output / "native_outputs" / f"candidate_{i:02d}.jpg"),
                    generated, [cv2.IMWRITE_JPEG_QUALITY, 96])

        reduced = cv2.resize(generated, (side, side), interpolation=cv2.INTER_AREA)
        mask_small = cv2.resize(mask, (side, side), interpolation=cv2.INTER_AREA)
        alpha = cv2.GaussianBlur(mask_small.astype(np.float32) / 255, (0, 0),
                                 max(1.5, side * 0.012))[..., None]
        edited = np.clip(reduced * alpha + window * (1 - alpha), 0, 255).astype(np.uint8)
        result = frame.copy()
        result[y0:y0 + side, x0:x0 + side] = edited
        subject_small = cv2.resize(subject, (side, side), interpolation=cv2.INTER_NEAREST)
        bx, by, bw, bh = cv2.boundingRect(subject_small)
        bbox = (x0 + bx, y0 + by, x0 + bx + bw, y0 + by + bh)
        sheet.append((result, bbox, 0.0, seed))
        cv2.imwrite(str(args.output / "images" / f"candidate_{i:02d}.jpg"), result,
                    [cv2.IMWRITE_JPEG_QUALITY, 96])
        preview = make_preview(result, bbox, f"SDXL + ControlNet + saved LoRA | {pose_name}")
        cv2.imwrite(str(args.output / "previews" / f"candidate_{i:02d}.jpg"), preview,
                    [cv2.IMWRITE_JPEG_QUALITY, 96])
        records.append({"candidate": i, "seed": seed, "pose": pose_name,
                        "frame": frame_path.name, "prompt": prompt})
        print(f"[candidate {i}] {pose_name} seed={seed}", flush=True)

    cv2.imwrite(str(args.output / "contact_sheet.jpg"),
                candidate_contact_sheet(sheet, sheet[0][1]), [cv2.IMWRITE_JPEG_QUALITY, 96])
    (args.output / "manifest.json").write_text(json.dumps({
        "pipeline": "single-pass SDXL inpaint + OpenPose ControlNet + saved LoRA",
        "base": BASE, "controlnet": CONTROLNET, "lora": str(args.lora),
        "lora_scale": args.lora_scale, "control_scale": args.control_scale,
        "strength": args.strength, "postprocess": "mask-boundary restoration only",
        "candidates": records}, indent=2))


if __name__ == "__main__":
    main()
