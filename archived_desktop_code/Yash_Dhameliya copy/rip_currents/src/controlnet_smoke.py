"""Three-candidate anatomy smoke test: SD1.5 inpainting + OpenPose ControlNet, no LoRA."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch
from diffusers import (ControlNetModel, StableDiffusionControlNetInpaintPipeline,
                       StableDiffusionXLControlNetInpaintPipeline, UniPCMultistepScheduler)
from huggingface_hub import try_to_load_from_cache
from PIL import Image

from config import Config
from generate import (candidate_contact_sheet, clean_subject_texture,
                      harmonize_and_submerge, patch_tint, pose_aware_submerge)
from placement import find_water_spot
from pose_control import freestyle_controls
from preview import make_preview


BASE_MODEL = "runwayml/stable-diffusion-inpainting"
CONTROLNET = "lllyasviel/control_v11p_sd15_openpose"
SDXL_BASE_MODEL = "diffusers/stable-diffusion-xl-1.0-inpainting-0.1"
SDXL_CONTROLNET = "xinsir/controlnet-openpose-sdxl-1.0"
PROMPT = ("photorealistic nadir drone photo, one small adult freestyle swimmer face-down mostly underwater, "
          "complete connected anatomy, natural joints, exactly two arms and two legs, dark fitted swimsuit, "
          "head and shoulders at surface, waist and complete legs visible through translucent teal water, ripples")
NEGATIVE = ("life jacket, life vest, flotation device, standing, vertical person, diving through air, flying, "
            "missing arm, missing leg, extra arm, extra leg, fused limbs, disconnected limbs, amputated, malformed "
            "anatomy, doll, mannequin, insect, bird, manta ray, cartoon, CGI, illustration, text, watermark")


def cached_source(repo: str) -> str:
    cached = try_to_load_from_cache(repo, "model_index.json")
    return str(Path(cached).parent) if isinstance(cached, str) else repo


def load_pipe(model: str):
    is_sdxl = model == "sdxl"
    controlnet_name = SDXL_CONTROLNET if is_sdxl else CONTROLNET
    base_name = SDXL_BASE_MODEL if is_sdxl else BASE_MODEL
    controlnet = ControlNetModel.from_pretrained(
        controlnet_name, torch_dtype=torch.float16, use_safetensors=True,
        low_cpu_mem_usage=True)
    pipeline_class = (StableDiffusionXLControlNetInpaintPipeline if is_sdxl
                      else StableDiffusionControlNetInpaintPipeline)
    pipe = pipeline_class.from_pretrained(
        cached_source(base_name), controlnet=controlnet, torch_dtype=torch.float16,
        variant="fp16", use_safetensors=True, safety_checker=None, requires_safety_checker=False)
    pipe.scheduler = UniPCMultistepScheduler.from_config(pipe.scheduler.config)
    pipe.enable_model_cpu_offload()
    pipe.vae.enable_slicing()
    return pipe


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--candidates", type=int, default=3)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--steps", type=int, default=35)
    parser.add_argument("--model", choices=("sd15", "sdxl"), default="sd15")
    parser.add_argument("--swimmer-length", type=int, default=90,
                        help="final swimmer length in full-frame pixels")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    for name in ("images", "previews", "controls"):
        (args.output / name).mkdir(parents=True, exist_ok=True)

    cfg = Config()
    frame_path = sorted(cfg.test_frames_dir.glob("*"))[0]
    frame = cv2.imread(str(frame_path))
    rng = np.random.default_rng(args.seed)
    swimmer_length = args.swimmer_length
    spot = find_water_spot(frame, swimmer_length, rng, cfg.edge_margin)
    if spot is None:
        raise RuntimeError(f"no calm-water placement in {frame_path}")

    side = round(swimmer_length / cfg.occupancy)
    H, W = frame.shape[:2]
    cx, cy = spot
    x0 = int(np.clip(cx - side // 2, 0, W - side))
    y0 = int(np.clip(cy - side // 2, 0, H - side))
    window = frame[y0:y0 + side, x0:x0 + side]
    generation_size = 1024 if args.model == "sdxl" else 512
    patch = cv2.resize(window, (generation_size, generation_size), interpolation=cv2.INTER_CUBIC)
    pose_rgb, subject, interaction, joints = freestyle_controls(generation_size, interaction_pad=0.10)
    cv2.imwrite(str(args.output / "controls" / "pose.png"), cv2.cvtColor(pose_rgb, cv2.COLOR_RGB2BGR))
    cv2.imwrite(str(args.output / "controls" / "subject_mask.png"), subject)
    cv2.imwrite(str(args.output / "controls" / "interaction_mask.png"), interaction)

    pipe = load_pipe(args.model)
    subject_side_for_bbox = cv2.resize(subject, (side, side), interpolation=cv2.INTER_NEAREST)
    bx, by, bw, bh = cv2.boundingRect(subject_side_for_bbox)
    bbox = (x0 + bx, y0 + by, x0 + bx + bw, y0 + by + bh)
    candidates, manifest = [], []
    for index in range(args.candidates):
        seed = args.seed + index * 10007
        generated = pipe(
            prompt=PROMPT, negative_prompt=NEGATIVE,
            image=Image.fromarray(cv2.cvtColor(patch, cv2.COLOR_BGR2RGB)),
            mask_image=Image.fromarray(interaction), control_image=Image.fromarray(pose_rgb),
            height=generation_size, width=generation_size, strength=1.0,
            guidance_scale=5.5 if args.model == "sdxl" else 7.0,
            controlnet_conditioning_scale=1.1, control_guidance_start=0.0,
            control_guidance_end=0.90, num_inference_steps=args.steps,
            generator=torch.Generator("cpu").manual_seed(seed),
        ).images[0]
        painted = cv2.resize(cv2.cvtColor(np.asarray(generated), cv2.COLOR_RGB2BGR),
                             (side, side), interpolation=cv2.INTER_AREA)
        subject_side = cv2.resize(subject, (side, side), interpolation=cv2.INTER_NEAREST)
        interaction_side = cv2.resize(interaction, (side, side), interpolation=cv2.INTER_NEAREST)
        painted = clean_subject_texture(painted, subject_side)
        painted = harmonize_and_submerge(window, painted, subject_side,
                                         0.10, 0.05)
        joints_side = joints * (side / generation_size)
        painted = pose_aware_submerge(window, painted, subject_side, joints_side)
        tint = patch_tint(window, painted, interaction_side, max(3, round(swimmer_length * 0.06)) | 1)
        alpha = cv2.GaussianBlur(interaction_side.astype(np.float32) / 255,
                                (max(3, round(cfg.feather * swimmer_length)) | 1,) * 2, 0)[..., None]
        result = frame.copy()
        result[y0:y0 + side, x0:x0 + side] = (painted * alpha + window * (1 - alpha)).astype(np.uint8)
        item = (result, bbox, tint, seed)
        candidates.append(item)
        name = f"candidate_{index:02d}"
        cv2.imwrite(str(args.output / "images" / f"{name}.jpg"), result,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        preview = make_preview(result, bbox, f"OpenPose candidate {index} | seed {seed} | tint={tint:.1f}")
        cv2.imwrite(str(args.output / "previews" / f"{name}.jpg"), preview,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        manifest.append({"candidate": index, "seed": seed, "patch_tint": round(tint, 2)})
        print(f"[candidate {index}] seed={seed} patch_tint={tint:.2f}", flush=True)

    cv2.imwrite(str(args.output / "contact_sheet.jpg"), candidate_contact_sheet(candidates, bbox),
                [cv2.IMWRITE_JPEG_QUALITY, 95])
    (args.output / "manifest.json").write_text(json.dumps({
        "mode": args.model,
        "base_model": SDXL_BASE_MODEL if args.model == "sdxl" else BASE_MODEL,
        "controlnet": SDXL_CONTROLNET if args.model == "sdxl" else CONTROLNET,
        "generation_size": generation_size, "final_swimmer_length_px": swimmer_length, "prompt": PROMPT,
        "negative_prompt": NEGATIVE, "frame": frame_path.name, "center": list(spot),
        "joints": np.round(joints, 2).tolist(), "candidates": manifest,
    }, indent=2))
    print(f"[done] {len(candidates)} candidates saved in {args.output}", flush=True)


if __name__ == "__main__":
    main()
