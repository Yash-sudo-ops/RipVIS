"""Two-stage swimmer smoke test: SDXL img2img anatomy, then pose-aware water compositing."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch
from diffusers import (ControlNetModel, StableDiffusionXLControlNetImg2ImgPipeline,
                       UniPCMultistepScheduler)
from huggingface_hub import try_to_load_from_cache
from PIL import Image

from config import Config
from generate import (candidate_contact_sheet, clean_subject_texture, patch_tint,
                      pose_aware_submerge)
from placement import find_water_spot
from pose_control import POSE_NAMES, swimmer_controls
from preview import make_preview


BASE_MODEL = "stabilityai/stable-diffusion-xl-base-1.0"
CONTROLNET = "xinsir/controlnet-openpose-sdxl-1.0"
PROMPT = ("photorealistic nadir drone photo of one adult full-body swimmer, prone face submerged looking down, "
          "swimming pose, complete connected torso, exactly two natural arms and two complete separated legs, "
          "correct shoulders elbows hips knees ankles, fitted swimwear, bare arms and lower legs, ocean water")
NEGATIVE = ("life jacket, flotation device, backstroke, face-up, supine, curled body, fetal pose, sitting, standing, cropped, missing limb, "
            "extra limb, fused legs, disconnected body, malformed anatomy, doll, CGI, illustration, text")

# Deliberately different silhouettes.  Mirrored freestyle strokes are useful for
# augmentation but look nearly identical in a three-image human-review sheet.
TEST_POSES = (
    ("freestyle_left", 0.0,
     "freestyle crawl, one arm reaching forward beyond the head, other arm sweeping beside the hip, straight flutter-kick legs"),
    ("breaststroke", 18.0,
     "breaststroke frog kick, both arms symmetrically reaching forward, both knees bent outward, feet separated"),
    ("streamline", -16.0,
     "streamline glide, both arms straight together beyond the head, long straight torso, two straight separated legs"),
)


def cached_source(repo: str) -> str:
    cached = try_to_load_from_cache(repo, "model_index.json")
    return str(Path(cached).parent) if isinstance(cached, str) else repo


def load_pipe():
    controlnet = ControlNetModel.from_pretrained(
        CONTROLNET, torch_dtype=torch.float16, use_safetensors=True, low_cpu_mem_usage=True)
    pipe = StableDiffusionXLControlNetImg2ImgPipeline.from_pretrained(
        cached_source(BASE_MODEL), controlnet=controlnet, torch_dtype=torch.float16,
        variant="fp16", use_safetensors=True)
    pipe.scheduler = UniPCMultistepScheduler.from_config(pipe.scheduler.config)
    pipe.enable_model_cpu_offload()
    pipe.vae.enable_slicing()
    return pipe


def match_generated_water(before: np.ndarray, generated: np.ndarray,
                          subject: np.ndarray, interaction: np.ndarray) -> np.ndarray:
    """Match generated water to the real patch without recolouring the swimmer."""
    subject_binary = subject > 0
    ring = (interaction > 0) & ~cv2.dilate(subject, np.ones((5, 5), np.uint8)).astype(bool)
    if not ring.any():
        return generated
    source_lab = cv2.cvtColor(before, cv2.COLOR_BGR2LAB).astype(np.float32)
    generated_lab = cv2.cvtColor(generated, cv2.COLOR_BGR2LAB).astype(np.float32)
    shift = np.median(source_lab[ring], axis=0) - np.median(generated_lab[ring], axis=0)
    shift = np.clip(shift, (-30, -18, -18), (30, 18, 18))
    matched_lab = generated_lab + shift
    matched = cv2.cvtColor(np.clip(matched_lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
    result = matched
    result[subject_binary] = generated[subject_binary]
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--candidates", type=int, default=3)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--steps", type=int, default=30)
    parser.add_argument("--swimmer-length", type=int, default=90)
    parser.add_argument("--lora-path", type=Path)
    parser.add_argument("--lora-scale", type=float, default=0.65)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    for name in ("images", "previews", "anatomy", "controls"):
        (args.output / name).mkdir(parents=True, exist_ok=True)

    cfg = Config()
    frame_path = sorted(cfg.test_frames_dir.glob("*"))[0]
    frame = cv2.imread(str(frame_path))
    rng = np.random.default_rng(args.seed)
    spot = find_water_spot(frame, args.swimmer_length, rng, cfg.edge_margin)
    if spot is None:
        raise RuntimeError(f"no calm-water placement in {frame_path}")
    cx, cy = spot
    side = round(args.swimmer_length / cfg.occupancy)
    height, width = frame.shape[:2]
    x0 = int(np.clip(cx - side // 2, 0, width - side))
    y0 = int(np.clip(cy - side // 2, 0, height - side))
    window = frame[y0:y0 + side, x0:x0 + side]

    generation_size = 1024
    patch = cv2.resize(window, (generation_size, generation_size), interpolation=cv2.INTER_CUBIC)
    pipe = load_pipe()
    if args.lora_path is not None:
        pipe.load_lora_weights(str(args.lora_path),
                               weight_name="pytorch_lora_weights.safetensors",
                               adapter_name="swimmer")
        pipe.set_adapters(["swimmer"], [args.lora_scale])

    candidates, records = [], []
    for index in range(args.candidates):
        seed = args.seed + index * 10007
        pose_name, pose_angle, pose_prompt = TEST_POSES[index % len(TEST_POSES)]
        pose, subject, interaction, joints = swimmer_controls(
            generation_size, pose_name, angle_degrees=pose_angle, interaction_pad=0.065)
        cv2.imwrite(str(args.output / "controls" / f"pose_{index:02d}_{pose_name}.png"),
                    cv2.cvtColor(pose, cv2.COLOR_RGB2BGR))
        cv2.imwrite(str(args.output / "controls" / f"subject_{index:02d}_{pose_name}.png"), subject)
        cv2.imwrite(str(args.output / "controls" / f"interaction_{index:02d}_{pose_name}.png"), interaction)
        subject_side = cv2.resize(subject, (side, side), interpolation=cv2.INTER_NEAREST)
        interaction_side = cv2.resize(interaction, (side, side), interpolation=cv2.INTER_NEAREST)
        bx, by, bw, bh = cv2.boundingRect(subject_side)
        bbox = (x0 + bx, y0 + by, x0 + bx + bw, y0 + by + bh)
        joints_side = joints * (side / generation_size)
        generated = pipe(
            prompt=f"{PROMPT}, {pose_prompt}", negative_prompt=NEGATIVE,
            image=Image.fromarray(cv2.cvtColor(patch, cv2.COLOR_BGR2RGB)),
            control_image=Image.fromarray(pose), strength=0.82,
            guidance_scale=6.0, controlnet_conditioning_scale=1.35,
            control_guidance_start=0.0, control_guidance_end=1.0,
            num_inference_steps=args.steps,
            generator=torch.Generator("cpu").manual_seed(seed),
        ).images[0]
        anatomy_rgb = np.asarray(generated)
        cv2.imwrite(str(args.output / "anatomy" / f"candidate_{index:02d}.jpg"),
                    cv2.cvtColor(anatomy_rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 95])
        painted = cv2.resize(cv2.cvtColor(anatomy_rgb, cv2.COLOR_RGB2BGR),
                             (side, side), interpolation=cv2.INTER_AREA)
        painted = match_generated_water(window, painted, subject_side, interaction_side)
        painted = clean_subject_texture(painted, subject_side)
        painted = pose_aware_submerge(window, painted, subject_side, joints_side)

        tint = patch_tint(window, painted, interaction_side,
                          max(3, round(args.swimmer_length * 0.06)) | 1)
        alpha = cv2.GaussianBlur(interaction_side.astype(np.float32) / 255,
                                (max(3, round(args.swimmer_length * 0.08)) | 1,) * 2, 0)[..., None]
        result = frame.copy()
        result[y0:y0 + side, x0:x0 + side] = np.clip(
            painted * alpha + window * (1 - alpha), 0, 255).astype(np.uint8)
        candidates.append((result, bbox, tint, seed))
        name = f"candidate_{index:02d}"
        cv2.imwrite(str(args.output / "images" / f"{name}.jpg"), result,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        preview = make_preview(result, bbox, f"two-stage SDXL {index} | seed {seed} | tint={tint:.1f}")
        cv2.imwrite(str(args.output / "previews" / f"{name}.jpg"), preview,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        records.append({"candidate": index, "seed": seed, "pose": pose_name,
                        "pose_angle": pose_angle, "pose_prompt": pose_prompt,
                        "patch_tint": round(tint, 2)})
        print(f"[candidate {index}] seed={seed} patch_tint={tint:.2f}", flush=True)

    cv2.imwrite(str(args.output / "contact_sheet.jpg"), candidate_contact_sheet(candidates, candidates[0][1]),
                [cv2.IMWRITE_JPEG_QUALITY, 95])
    (args.output / "manifest.json").write_text(json.dumps({
        "pipeline": "SDXL ControlNet img2img anatomy -> pose-aware submersion",
        "base_model": BASE_MODEL, "controlnet": CONTROLNET,
        "lora_path": str(args.lora_path) if args.lora_path else None,
        "lora_scale": args.lora_scale if args.lora_path else None,
        "prompt": PROMPT, "negative_prompt": NEGATIVE,
        "generation_size": generation_size, "final_swimmer_length_px": args.swimmer_length,
        "frame": frame_path.name, "center": list(spot), "candidates": records,
    }, indent=2))
    print(f"[done] {len(candidates)} candidates saved in {args.output}", flush=True)


if __name__ == "__main__":
    main()
