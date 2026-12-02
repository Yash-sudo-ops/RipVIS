"""Native SDXL inpainting of a swimmer into RipVIS water.

Unlike the earlier img2img route, this pipeline does not generate a separate
square scene and paste it into the frame.  SDXL receives the real RipVIS water
crop plus one broad, non-anatomical edit region, and jointly synthesizes the
swimmer, surface ripples, refraction, and wake in that context.

No ControlNet, OpenPose, pose image, skeleton, or person-shaped mask is used.
"""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch
from diffusers import StableDiffusionXLInpaintPipeline, UniPCMultistepScheduler
from huggingface_hub import try_to_load_from_cache
from PIL import Image

from config import Config
from generate import candidate_contact_sheet
from placement import find_water_spot
from preview import make_preview


INPAINT_MODEL = "diffusers/stable-diffusion-xl-1.0-inpainting-0.1"
POSE_TEXTS = (
    ("freestyle_left", "left freestyle; left arm above water, right arm and both legs below crossing waves"),
    ("freestyle_right", "right freestyle; right elbow above water, left arm and both legs below crossing waves"),
    ("breaststroke_outsweep", "breaststroke outsweep; two bent arms at surface, frog-kick legs below water"),
    ("breaststroke_glide", "breaststroke glide; head above water, arms forward, joined legs below water"),
    ("front_crawl_breathing", "front crawl breathing; side-facing head and one elbow above, hips and legs below water"),
    ("backstroke", "backstroke; face and chest above, hips and kicking legs below crossing water"),
    ("sidestroke", "sidestroke; connected body, staggered arms, scissor-kick legs below water"),
    ("butterfly", "butterfly recovery; chest and two arms above, joined legs below water"),
    ("streamlined_kick", "streamlined kick; arms forward, head at surface, torso and two feet below water"),
    ("relaxed_crawl", "relaxed crawl; asymmetric arms, connected torso, two legs beneath surface ripples"),
)
PROMPT_PREFIX = (
    "photorealistic nadir drone photo; one complete adult swimmer intersecting the water surface; "
    "natural anatomy; water visibly crosses the body; clear skin and realistic swimwear"
)
NEGATIVE = (
    "pasted, floating, dry body, cropped body, missing limbs, extra limbs, fused limbs, "
    "disconnected limbs, malformed anatomy, duplicate person, CGI, illustration, blur, noise"
)
SURFACE_REFINE_PROMPT = (
    "photorealistic nadir drone swimmer at ocean surface, preserve the same complete person and natural swimming "
    "posture, head upper back and one arm above water, hips and legs beneath water, translucent wave ripples crossing "
    "torso and legs, submerged limbs refracted and partly occluded by moving water, attached wake"
)


def cached_source(repo: str) -> str:
    cached = try_to_load_from_cache(repo, "model_index.json")
    if not isinstance(cached, str):
        raise FileNotFoundError(f"{repo} is not available in the local Hugging Face cache")
    return str(Path(cached).parent)


def load_pipe(lora_path: Path, lora_scale: float):
    pipe = StableDiffusionXLInpaintPipeline.from_pretrained(
        cached_source(INPAINT_MODEL), torch_dtype=torch.float16,
        variant="fp16", use_safetensors=True, local_files_only=True)
    pipe.scheduler = UniPCMultistepScheduler.from_config(pipe.scheduler.config)
    pipe.load_lora_weights(str(lora_path),
                           weight_name="pytorch_lora_weights.safetensors",
                           adapter_name="swimmer")
    pipe.set_adapters(["swimmer"], [lora_scale])
    pipe.enable_model_cpu_offload()
    pipe.vae.enable_slicing()
    return pipe


def broad_edit_region(size: int, rng: np.random.Generator) -> tuple[np.ndarray, dict]:
    """Broad water canvas, deliberately unrelated to human anatomy."""
    mask = np.zeros((size, size), np.uint8)
    center = (round(size * rng.uniform(0.48, 0.52)),
              round(size * rng.uniform(0.48, 0.52)))
    angle = float(rng.uniform(-38, 38))
    long_axis = float(rng.uniform(0.31, 0.37))
    short_axis = float(rng.uniform(0.20, 0.25))
    axes = (round(size * long_axis), round(size * short_axis))
    cv2.ellipse(mask, center, axes, angle, 0, 360, 255, -1)
    # Slight asymmetric water-interaction room for wake and splash.
    wake_offset = int(size * rng.uniform(0.08, 0.14))
    radians = np.deg2rad(angle)
    wake_center = (round(center[0] + wake_offset * np.cos(radians)),
                   round(center[1] + wake_offset * np.sin(radians)))
    cv2.ellipse(mask, wake_center,
                (round(size * rng.uniform(0.16, 0.21)),
                 round(size * rng.uniform(0.10, 0.14))),
                angle, 0, 360, 255, -1)
    return mask, {"center": list(center), "angle_deg": round(angle, 2),
                  "axes": list(axes)}


def feathered_edit_alpha(mask: np.ndarray, output_size: int) -> np.ndarray:
    resized = cv2.resize(mask, (output_size, output_size), interpolation=cv2.INTER_AREA)
    sigma = max(2.0, output_size * 0.045)
    return cv2.GaussianBlur(resized.astype(np.float32) / 255.0, (0, 0), sigma)[..., None]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lora-path", type=Path, required=True)
    parser.add_argument("--lora-scale", type=float, default=0.20)
    parser.add_argument("--candidates", type=int, default=3)
    parser.add_argument("--seed", type=int, default=12007)
    parser.add_argument("--steps", type=int, default=40)
    parser.add_argument("--swimmer-length", type=int, default=90)
    parser.add_argument("--strength", type=float, default=0.99)
    parser.add_argument("--surface-refine-strength", type=float, default=0.34)
    parser.add_argument("--surface-refine", action=argparse.BooleanOptionalAction,
                        default=False,
                        help="optional second inpaint pass; disabled by default to preserve anatomy")
    parser.add_argument("--life-jacket", action=argparse.BooleanOptionalAction,
                        default=False,
                        help="allow and explicitly request the life jackets present in the real training set")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    if not (args.lora_path / "pytorch_lora_weights.safetensors").exists():
        raise FileNotFoundError(f"trained LoRA not found in {args.lora_path}")
    for name in ("images", "previews", "native_inpaint_outputs", "surface_refine_outputs",
                 "edit_regions", "source_windows"):
        (args.output / name).mkdir(parents=True, exist_ok=True)

    cfg = Config()
    frame_paths = sorted(path for path in cfg.test_frames_dir.glob("*")
                         if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png"})
    if not frame_paths:
        raise FileNotFoundError(f"no RipVIS frames in {cfg.test_frames_dir}")
    rng = np.random.default_rng(args.seed)
    generation_size = 1024
    pipe = load_pipe(args.lora_path, args.lora_scale)

    candidates, records = [], []
    for index in range(args.candidates):
        frame_path = frame_paths[index % len(frame_paths)]
        frame = cv2.imread(str(frame_path))
        candidate_length = round(args.swimmer_length * (0.90 + 0.025 * (index % 9)))
        spot = find_water_spot(frame, candidate_length, rng, cfg.edge_margin)
        if spot is None:
            raise RuntimeError(f"no calm-water placement in {frame_path}")
        cx, cy = spot
        side = round(candidate_length / cfg.occupancy)
        height, width = frame.shape[:2]
        x0 = int(np.clip(cx - side // 2, 0, width - side))
        y0 = int(np.clip(cy - side // 2, 0, height - side))
        real_window = frame[y0:y0 + side, x0:x0 + side]
        source = cv2.resize(real_window, (generation_size, generation_size),
                            interpolation=cv2.INTER_CUBIC)
        edit_region, mask_record = broad_edit_region(generation_size, rng)
        cv2.imwrite(str(args.output / "edit_regions" / f"candidate_{index:02d}.png"), edit_region)
        cv2.imwrite(str(args.output / "source_windows" / f"candidate_{index:02d}.jpg"), source,
                    [cv2.IMWRITE_JPEG_QUALITY, 96])
        seed = args.seed + index * 10007
        pose_name, pose_text = POSE_TEXTS[index % len(POSE_TEXTS)]
        # Put the pose and above/below-water relationship first so CLIP never
        # truncates the conditioning that matters most for this task.
        attire = ("wearing a fitted orange life jacket"
                  if args.life_jacket else "wearing dark swimwear without a life jacket")
        prompt = f"{pose_text}. {PROMPT_PREFIX}; {attire}"
        negative_prompt = (NEGATIVE if args.life_jacket else f"{NEGATIVE}, life jacket")
        candidate_lora_scale = float(np.clip(args.lora_scale + 0.05 * ((index % 5) - 2),
                                             0.05, 1.0))
        pipe.set_adapters(["swimmer"], [candidate_lora_scale])
        generated_pil = pipe(
            prompt=prompt,
            negative_prompt=negative_prompt,
            image=Image.fromarray(cv2.cvtColor(source, cv2.COLOR_BGR2RGB)),
            mask_image=Image.fromarray(edit_region),
            strength=args.strength,
            guidance_scale=7.0,
            num_inference_steps=args.steps,
            generator=torch.Generator("cpu").manual_seed(seed),
        ).images[0]
        generated = cv2.cvtColor(np.asarray(generated_pil), cv2.COLOR_RGB2BGR)
        cv2.imwrite(str(args.output / "native_inpaint_outputs" / f"candidate_{index:02d}.jpg"), generated,
                    [cv2.IMWRITE_JPEG_QUALITY, 96])

        # The optional second pass can improve surface coverage, but it may also
        # redraw correct limbs.  The one-pass default keeps the exact anatomy
        # generated by the trained checkpoint and lets training learn the water
        # intersection directly.
        if args.surface_refine:
            refined_pil = pipe(
                prompt=SURFACE_REFINE_PROMPT,
                negative_prompt=negative_prompt,
                image=generated_pil,
                mask_image=Image.fromarray(edit_region),
                strength=args.surface_refine_strength,
                guidance_scale=6.5,
                num_inference_steps=args.steps,
                generator=torch.Generator("cpu").manual_seed(seed + 500003),
            ).images[0]
            refined = cv2.cvtColor(np.asarray(refined_pil), cv2.COLOR_RGB2BGR)
            cv2.imwrite(str(args.output / "surface_refine_outputs" / f"candidate_{index:02d}.jpg"), refined,
                        [cv2.IMWRITE_JPEG_QUALITY, 96])
        else:
            refined = generated

        edited_window = cv2.resize(refined, (side, side), interpolation=cv2.INTER_AREA)
        # VAE encode/decode changes even nominally unmasked pixels slightly. Use
        # the broad *interaction-region* mask (never a person silhouette) to
        # restore exact RipVIS pixels outside the requested edit. This is normal
        # inpaint compositing and prevents a visible square decoder footprint.
        edit_alpha = feathered_edit_alpha(edit_region, side)
        native_edit = np.clip(
            edited_window.astype(np.float32) * edit_alpha
            + real_window.astype(np.float32) * (1.0 - edit_alpha),
            0, 255,
        ).astype(np.uint8)
        result = frame.copy()
        result[y0:y0 + side, x0:x0 + side] = native_edit

        bbox_width = candidate_length
        bbox_height = max(30, round(candidate_length * 0.55))
        bbox = (cx - bbox_width // 2, cy - bbox_height // 2,
                cx + bbox_width // 2, cy + bbox_height // 2)
        border = max(2, round(side * 0.05))
        boundary = np.zeros((side, side), bool)
        boundary[:border] = boundary[-border:] = True
        boundary[:, :border] = boundary[:, -border:] = True
        edge_error = float(np.mean(cv2.absdiff(native_edit, real_window)[boundary]))
        candidates.append((result, bbox, edge_error, seed))
        cv2.imwrite(str(args.output / "images" / f"candidate_{index:02d}.jpg"), result,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        preview = make_preview(result, bbox,
                               f"native SDXL inpaint {pose_name} | seed {seed} | no ControlNet")
        cv2.imwrite(str(args.output / "previews" / f"candidate_{index:02d}.jpg"), preview,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        records.append({"candidate": index, "seed": seed, "text_pose": pose_name,
                        "prompt": prompt, "edge_error": round(edge_error, 3),
                        "frame": frame_path.name, "center": list(spot),
                        "swimmer_length_px": candidate_length,
                        "lora_scale": round(candidate_lora_scale, 3),
                        "mask": mask_record})
        print(f"[candidate {index}] {pose_name} seed={seed} edge_error={edge_error:.3f}", flush=True)

    cv2.imwrite(str(args.output / "contact_sheet.jpg"),
                candidate_contact_sheet(candidates, candidates[0][1]),
                [cv2.IMWRITE_JPEG_QUALITY, 95])
    (args.output / "manifest.json").write_text(json.dumps({
        "pipeline": ("two-pass native SDXL inpaint + trained LoRA" if args.surface_refine
                     else "one-pass native SDXL inpaint + trained LoRA"),
        "base_model": INPAINT_MODEL,
        "controlnet": None,
        "openpose": False,
        "pose_maps": False,
        "person_masks": False,
        "edit_region": "broad non-anatomical water region",
        "surface_refine_strength": args.surface_refine_strength,
        "surface_refine_enabled": args.surface_refine,
        "surface_refine_prompt": SURFACE_REFINE_PROMPT,
        "postprocess": "original RipVIS restored outside broad edit region; no person alpha, veil, recolouring, or sharpening",
        "lora_path": str(args.lora_path),
        "lora_scale": args.lora_scale,
        "life_jacket_requested": args.life_jacket,
        "negative_prompt": (NEGATIVE if args.life_jacket else f"{NEGATIVE}, life jacket"),
        "generation_size": generation_size,
        "final_swimmer_length_px": args.swimmer_length,
        "frames": [path.name for path in frame_paths],
        "candidates": records,
    }, indent=2))
    print(f"[done] {len(candidates)} native-inpaint candidates saved in {args.output}", flush=True)


if __name__ == "__main__":
    main()
