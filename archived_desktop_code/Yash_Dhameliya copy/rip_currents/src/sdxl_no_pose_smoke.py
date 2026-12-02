"""Text-only SDXL swimmer smoke test using the trained LoRA.

This path intentionally has no ControlNet, OpenPose, skeleton, pose map, or
person-shaped mask.  SDXL generates the swimmer and its water contact as one
image.  Stage 3 preserves the complete centre of that generated image and only
feathers/colour-matches the outer water border into the drone frame.
"""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch
from diffusers import StableDiffusionXLImg2ImgPipeline, UniPCMultistepScheduler
from huggingface_hub import try_to_load_from_cache
from PIL import Image

from config import Config
from generate import candidate_contact_sheet
from placement import find_water_spot
from preview import make_preview


BASE_MODEL = "stabilityai/stable-diffusion-xl-base-1.0"
POSE_PROMPTS = (
    ("freestyle_left", "freestyle crawl, left arm reaching forward, right arm sweeping beside hip"),
    ("freestyle_right", "freestyle crawl, right arm reaching forward, left arm sweeping beside hip"),
    ("freestyle_recovery", "front crawl, one bent elbow recovering above water, opposite arm forward underwater"),
    ("breaststroke_pull", "breaststroke pull, both elbows bent outward, hands sweeping toward chest"),
    ("breaststroke_kick", "breaststroke glide, arms forward, two frog-kick legs bent outward"),
    ("butterfly", "butterfly stroke, both arms entering water ahead of shoulders, separated dolphin-kick legs"),
    ("streamline", "streamline glide, both arms beyond head, long torso, two straight separated legs"),
    ("sidestroke", "sidestroke, lower arm forward, upper arm at torso, scissor kick"),
    ("prone_kick", "relaxed prone swimming, arms gently spread, two separated flutter-kick legs"),
    ("freestyle_breath", "front crawl breathing stroke, head turned slightly, one arm forward, other elbow raised"),
)
PROMPT_PREFIX = (
    "photorealistic nadir drone photo, small adult swimmer at ocean surface, face down, correct full-body anatomy, "
    "dark swimwear, no life jacket, head upper back and one arm above surface, hips and legs underwater, "
    "ripples crossing torso, refracted underwater limbs, attached wake"
)
NEGATIVE = (
    "fully underwater, deep underwater, dry body on top of water, pasted cutout, floating above water, life jacket, "
    "cropped, missing limb, extra limb, fused limb, disconnected limb, malformed anatomy, duplicate, close-up, CGI, illustration, text"
)


def cached_source(repo: str) -> str:
    cached = try_to_load_from_cache(repo, "model_index.json")
    if not isinstance(cached, str):
        raise FileNotFoundError(f"{repo} is not available in the local Hugging Face cache")
    return str(Path(cached).parent)


def load_pipe(lora_path: Path, lora_scale: float):
    """Load plain SDXL img2img plus the trained adapter; never load ControlNet."""
    pipe = StableDiffusionXLImg2ImgPipeline.from_pretrained(
        cached_source(BASE_MODEL), torch_dtype=torch.float16,
        variant="fp16", use_safetensors=True, local_files_only=True)
    pipe.scheduler = UniPCMultistepScheduler.from_config(pipe.scheduler.config)
    pipe.load_lora_weights(str(lora_path),
                           weight_name="pytorch_lora_weights.safetensors",
                           adapter_name="swimmer")
    pipe.set_adapters(["swimmer"], [lora_scale])
    pipe.enable_model_cpu_offload()
    pipe.vae.enable_slicing()
    return pipe


def border_weight(height: int, width: int, fade_fraction: float = 0.18) -> np.ndarray:
    """Return 0 at the patch edge and 1 in the centre, with no body geometry."""
    yy, xx = np.indices((height, width), dtype=np.float32)
    edge_distance = np.minimum.reduce((xx, width - 1 - xx, yy, height - 1 - yy))
    fade = max(2.0, min(height, width) * fade_fraction)
    t = np.clip(edge_distance / fade, 0.0, 1.0)
    return (0.5 - 0.5 * np.cos(np.pi * t))[..., None]


def match_outer_water(real: np.ndarray, generated: np.ndarray,
                      preserve_fraction: float = 0.64) -> np.ndarray:
    """Colour-match only outer water; keep the generated centre pixel-exact."""
    height, width = generated.shape[:2]
    yy, xx = np.indices((height, width), dtype=np.float32)
    nx = np.abs(xx - (width - 1) / 2) / max(1.0, width / 2)
    ny = np.abs(yy - (height - 1) / 2) / max(1.0, height / 2)
    radius = np.maximum(nx, ny)
    outer = radius > 0.78
    if not outer.any():
        return generated.copy()

    real_lab = cv2.cvtColor(real, cv2.COLOR_BGR2LAB).astype(np.float32)
    generated_lab = cv2.cvtColor(generated, cv2.COLOR_BGR2LAB).astype(np.float32)
    shift = np.median(real_lab[outer], axis=0) - np.median(generated_lab[outer], axis=0)
    shift = np.clip(shift, (-24, -14, -14), (24, 14, 14))
    correction = np.clip((radius - preserve_fraction) / max(0.01, 1.0 - preserve_fraction), 0, 1)
    corrected_lab = generated_lab + correction[..., None] * shift
    corrected = cv2.cvtColor(np.clip(corrected_lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
    corrected[radius <= preserve_fraction] = generated[radius <= preserve_fraction]
    return corrected


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lora-path", type=Path, required=True)
    parser.add_argument("--lora-scale", type=float, default=0.20)
    parser.add_argument("--candidates", type=int, default=3)
    parser.add_argument("--seed", type=int, default=7411)
    parser.add_argument("--steps", type=int, default=40)
    parser.add_argument("--swimmer-length", type=int, default=90)
    parser.add_argument("--strength", type=float, default=0.82)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    if not (args.lora_path / "pytorch_lora_weights.safetensors").exists():
        raise FileNotFoundError(f"trained LoRA not found in {args.lora_path}")
    for name in ("images", "previews", "model_outputs", "blend_mattes"):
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
    real_window = frame[y0:y0 + side, x0:x0 + side]
    generation_size = 1024
    source_patch = cv2.resize(real_window, (generation_size, generation_size), interpolation=cv2.INTER_CUBIC)

    pipe = load_pipe(args.lora_path, args.lora_scale)
    candidates, records = [], []
    for index in range(args.candidates):
        seed = args.seed + index * 10007
        pose_name, pose_text = POSE_PROMPTS[index % len(POSE_PROMPTS)]
        prompt = f"{PROMPT_PREFIX}, {pose_text}"
        generated_pil = pipe(
            prompt=prompt,
            negative_prompt=NEGATIVE,
            image=Image.fromarray(cv2.cvtColor(source_patch, cv2.COLOR_BGR2RGB)),
            strength=args.strength,
            guidance_scale=6.0,
            num_inference_steps=args.steps,
            generator=torch.Generator("cpu").manual_seed(seed),
        ).images[0]
        generated = cv2.cvtColor(np.asarray(generated_pil), cv2.COLOR_RGB2BGR)
        cv2.imwrite(str(args.output / "model_outputs" / f"candidate_{index:02d}.jpg"), generated,
                    [cv2.IMWRITE_JPEG_QUALITY, 96])

        # Stage 3: preserve the model's entire centre output.  This matte only
        # fades the rectangular patch edge and contains no anatomy information.
        body_and_water = cv2.resize(generated, (side, side), interpolation=cv2.INTER_AREA)
        matched = match_outer_water(real_window, body_and_water)
        alpha = border_weight(side, side)
        cv2.imwrite(str(args.output / "blend_mattes" / f"candidate_{index:02d}.png"),
                    np.rint(alpha[..., 0] * 255).astype(np.uint8))
        composite = np.clip(matched * alpha + real_window * (1 - alpha), 0, 255).astype(np.uint8)
        result = frame.copy()
        result[y0:y0 + side, x0:x0 + side] = composite

        bbox_width = args.swimmer_length
        bbox_height = max(30, round(args.swimmer_length * 0.48))
        bbox = (cx - bbox_width // 2, cy - bbox_height // 2,
                cx + bbox_width // 2, cy + bbox_height // 2)
        edge_error = float(np.mean(cv2.absdiff(composite, real_window)[alpha[..., 0] < 0.08]))
        candidates.append((result, bbox, edge_error, seed))
        cv2.imwrite(str(args.output / "images" / f"candidate_{index:02d}.jpg"), result,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        preview = make_preview(result, bbox,
                               f"SDXL text-only {pose_name} | seed {seed} | no OpenPose")
        cv2.imwrite(str(args.output / "previews" / f"candidate_{index:02d}.jpg"), preview,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        records.append({"candidate": index, "seed": seed, "text_pose": pose_name,
                        "prompt": prompt, "edge_error": round(edge_error, 3)})
        print(f"[candidate {index}] {pose_name} seed={seed} edge_error={edge_error:.3f}", flush=True)

    cv2.imwrite(str(args.output / "contact_sheet.jpg"),
                candidate_contact_sheet(candidates, candidates[0][1]),
                [cv2.IMWRITE_JPEG_QUALITY, 95])
    for start in range(0, len(candidates), 5):
        page = candidates[start:start + 5]
        cv2.imwrite(str(args.output / f"contact_sheet_{start:02d}_{start + len(page) - 1:02d}.jpg"),
                    candidate_contact_sheet(page, page[0][1]),
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
    manifest = {
        "pipeline": "plain SDXL img2img + trained LoRA; text-only anatomy",
        "base_model": BASE_MODEL,
        "controlnet": None,
        "openpose": False,
        "pose_maps": False,
        "anatomy_masks": False,
        "stage_3": "preserve full model-generated centre; match and feather only outer water border",
        "lora_path": str(args.lora_path),
        "lora_scale": args.lora_scale,
        "negative_prompt": NEGATIVE,
        "generation_size": generation_size,
        "final_swimmer_length_px": args.swimmer_length,
        "frame": frame_path.name,
        "center": list(spot),
        "candidates": records,
    }
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"[done] {len(candidates)} no-OpenPose candidates saved in {args.output}", flush=True)


if __name__ == "__main__":
    main()
