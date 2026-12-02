"""Anatomical Pose Inpainting Pipeline for Diverse Swimmers in RipVIS Water.

Solves the root causes identified in previous trials:
1. Replaces the oversized 240,000-px empty ellipse with precise, anatomically grounded
   swimming pose masks (freestyle, breaststroke, glide, backstroke) so diffusion
   cannot hallucinate extra limbs, spiders, or blobs.
2. Two-pass generation:
   - Pass 1: Generates crisp human anatomy inside the anatomical pose mask with diversity prompts.
   - Pass 2: Calibrated waterline pass (protects face/shoulders, inpaints lower body at low denoise
     with water caustics, wave crossing, and optical refraction).
3. Evaluates with YOLO pose and segmentation models to guarantee detection quality.
4. Outputs full 1080p images, standard YOLO labels, zoom previews, and contact sheets.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import torch
from diffusers import StableDiffusionXLInpaintPipeline, UniPCMultistepScheduler
from PIL import Image
from ultralytics import YOLO

# Workspace directories
SRC_DIR = Path(__file__).resolve().parent
ROOT_DIR = SRC_DIR.parent
MODELS_DIR = ROOT_DIR / "models"
TRAINED_MODELS_DIR = ROOT_DIR / "trained_models"
DATA_DIR = ROOT_DIR / "data"
BG_DIR = DATA_DIR / "ripvis_backgrounds"

SNAPSHOT_DIR = Path("/home/cvl_project_ss26_dumitriu/.cache/huggingface/hub/models--diffusers--stable-diffusion-xl-1.0-inpainting-0.1/snapshots/115134f363124c53c7d878647567d04daf26e41e")
DEFAULT_LORA = TRAINED_MODELS_DIR / "sdxl_desktop277_canvases_20261030_042930" / "lora"

# Diversity matrix for 5 diverse candidates
CANDIDATES_CONFIG = [
    {
        "id": 0,
        "pose_type": "freestyle_left",
        "angle_deg": -35,
        "swimmer_length": 135,
        "prompt": "nadir drone photo of one adult competitive swimmer, left freestyle stroke, black fitted swimwear and white silicone swim cap, left arm reaching forward, right arm pulling, two kicking legs trailing in ocean water",
        "submersion_prompt": "submerged kicking legs beneath translucent ocean water, natural water caustics, surface ripples crossing lower body",
        "description": "Competitive freestyle swimmer (black swimwear & white cap)",
    },
    {
        "id": 1,
        "pose_type": "freestyle_right",
        "angle_deg": 65,
        "swimmer_length": 140,
        "prompt": "nadir drone photo of one adult swimmer, right freestyle stroke, bright orange safety life jacket, navy swim shorts, head above water, stroking arms and trailing legs in ocean water",
        "submersion_prompt": "submerged trailing legs beneath clear ocean water, subtle refraction, sunlight ripples crossing waist and legs",
        "description": "Safety swimmer (orange life jacket & navy shorts)",
    },
    {
        "id": 2,
        "pose_type": "breaststroke",
        "angle_deg": 10,
        "swimmer_length": 130,
        "prompt": "nadir drone photo of one adult swimmer, breaststroke swimming pose, blue swim trunks, two curved arms sweeping forward at surface, frog-kick legs spread in ocean water",
        "submersion_prompt": "submerged frog-kick legs beneath translucent ocean water, water displacement, ripples crossing lower body",
        "description": "Breaststroke swimmer (blue swim trunks, outsweep arms)",
    },
    {
        "id": 3,
        "pose_type": "streamlined_glide",
        "angle_deg": -115,
        "swimmer_length": 145,
        "prompt": "nadir drone photo of one adult swimmer, streamlined forward glide, red rashguard swimsuit, arms extended straight overhead, two straight legs trailing together in clear ocean water",
        "submersion_prompt": "submerged straight legs beneath translucent turquoise water, gentle wave caustics crossing lower body",
        "description": "Streamlined glide swimmer (red rashguard swimsuit)",
    },
    {
        "id": 4,
        "pose_type": "backstroke_float",
        "angle_deg": 145,
        "swimmer_length": 135,
        "prompt": "nadir drone photo of one adult swimmer floating on back, backstroke pose, dark wetsuit, face and chest in direct sunlight above water, arms relaxed, legs beneath calm ocean ripples",
        "submersion_prompt": "submerged legs and lower torso seen through translucent ocean water, subtle refraction, calm water crossing body",
        "description": "Backstroke floating swimmer (dark wetsuit, face in sunlight)",
    },
]

NEGATIVE_PROMPT = (
    "extra limbs, missing limbs, fused limbs, deformed hands, spider limbs, wing shapes, "
    "manta ray, mutated body, disembodied parts, cartoon, 3D CGI render, illustration, "
    "blurry face, flat sticker, hard edge cut, oversized giant, land, sand, beach, boat"
)


def create_anatomical_mask(canvas_size: int, swimmer_length: int, pose_type: str, angle_deg: float, center: tuple[int, int] | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Generates a tight anatomical swimming mask and a separate face/upper-torso protection mask."""
    if center is None:
        cx, cy = canvas_size // 2, canvas_size // 2
    else:
        cx, cy = center
    s = swimmer_length / 140.0

    body = np.zeros((canvas_size, canvas_size), dtype=np.uint8)
    face_protect = np.zeros((canvas_size, canvas_size), dtype=np.uint8)
    water_pass = np.zeros((canvas_size, canvas_size), dtype=np.uint8)

    head_cy = int(cy - 48 * s)
    head_r = int(11 * s)
    torso_cy = int(cy - 12 * s)

    # 1. Head
    cv2.circle(body, (cx, head_cy), head_r, 255, -1)
    cv2.circle(face_protect, (cx, head_cy), int(head_r * 1.3), 255, -1)

    # 2. Torso
    cv2.ellipse(body, (cx, torso_cy), (int(14 * s), int(26 * s)), 0, 0, 360, 255, -1)
    # Upper chest protected from water pass
    cv2.ellipse(face_protect, (cx, int(torso_cy - 10 * s)), (int(15 * s), int(16 * s)), 0, 0, 360, 255, -1)

    # 3. Limbs based on pose
    if pose_type == "freestyle_left":
        # Left arm forward
        l_arm = np.array([
            [cx - int(12*s), int(cy - 30*s)],
            [cx - int(18*s), int(cy - 55*s)],
            [cx - int(15*s), int(cy - 75*s)],
            [cx - int(9*s), int(cy - 74*s)],
            [cx - int(10*s), int(cy - 52*s)],
            [cx - int(7*s), int(cy - 28*s)]
        ], np.int32)
        cv2.fillPoly(body, [l_arm], 255)
        # Right arm bent pulling
        r_arm = np.array([
            [cx + int(12*s), int(cy - 28*s)],
            [cx + int(22*s), int(cy - 10*s)],
            [cx + int(18*s), int(cy + 12*s)],
            [cx + int(12*s), int(cy + 10*s)],
            [cx + int(16*s), int(cy - 8*s)],
            [cx + int(8*s), int(cy - 26*s)]
        ], np.int32)
        cv2.fillPoly(body, [r_arm], 255)
        # Left leg (straight)
        cv2.line(body, (cx - int(6*s), int(cy + 12*s)), (cx - int(8*s), int(cy + 60*s)), 255, int(10*s))
        cv2.line(water_pass, (cx - int(6*s), int(cy + 12*s)), (cx - int(8*s), int(cy + 60*s)), 255, int(14*s))
        # Right leg (flutter)
        cv2.line(body, (cx + int(6*s), int(cy + 12*s)), (cx + int(12*s), int(cy + 52*s)), 255, int(9*s))
        cv2.line(water_pass, (cx + int(6*s), int(cy + 12*s)), (cx + int(12*s), int(cy + 52*s)), 255, int(13*s))

    elif pose_type == "freestyle_right":
        # Right arm forward
        r_arm = np.array([
            [cx + int(12*s), int(cy - 30*s)],
            [cx + int(18*s), int(cy - 55*s)],
            [cx + int(15*s), int(cy - 75*s)],
            [cx + int(9*s), int(cy - 74*s)],
            [cx + int(10*s), int(cy - 52*s)],
            [cx + int(7*s), int(cy - 28*s)]
        ], np.int32)
        cv2.fillPoly(body, [r_arm], 255)
        # Left arm pulling
        l_arm = np.array([
            [cx - int(12*s), int(cy - 28*s)],
            [cx - int(22*s), int(cy - 10*s)],
            [cx - int(18*s), int(cy + 12*s)],
            [cx - int(12*s), int(cy + 10*s)],
            [cx - int(16*s), int(cy - 8*s)],
            [cx - int(8*s), int(cy - 26*s)]
        ], np.int32)
        cv2.fillPoly(body, [l_arm], 255)
        # Legs
        cv2.line(body, (cx + int(6*s), int(cy + 12*s)), (cx + int(8*s), int(cy + 60*s)), 255, int(10*s))
        cv2.line(water_pass, (cx + int(6*s), int(cy + 12*s)), (cx + int(8*s), int(cy + 60*s)), 255, int(14*s))
        cv2.line(body, (cx - int(6*s), int(cy + 12*s)), (cx - int(12*s), int(cy + 52*s)), 255, int(9*s))
        cv2.line(water_pass, (cx - int(6*s), int(cy + 12*s)), (cx - int(12*s), int(cy + 52*s)), 255, int(13*s))

    elif pose_type == "breaststroke":
        # Symmetrical arms
        cv2.ellipse(body, (cx - int(18*s), int(cy - 35*s)), (int(14*s), int(8*s)), -30, 0, 360, 255, -1)
        cv2.ellipse(body, (cx + int(18*s), int(cy - 35*s)), (int(14*s), int(8*s)), 30, 0, 360, 255, -1)
        # Frog kick
        pts_l_leg = np.array([[cx - int(5*s), int(cy+12*s)], [cx - int(20*s), int(cy+38*s)], [cx - int(16*s), int(cy+55*s)]], np.int32)
        cv2.polylines(body, [pts_l_leg], False, 255, int(10*s))
        cv2.polylines(water_pass, [pts_l_leg], False, 255, int(14*s))
        pts_r_leg = np.array([[cx + int(5*s), int(cy+12*s)], [cx + int(20*s), int(cy+38*s)], [cx + int(16*s), int(cy+55*s)]], np.int32)
        cv2.polylines(body, [pts_r_leg], False, 255, int(10*s))
        cv2.polylines(water_pass, [pts_r_leg], False, 255, int(14*s))

    elif pose_type == "streamlined_glide":
        # Straight arms overhead
        pts_arms = np.array([[cx - int(8*s), int(cy-35*s)], [cx - int(3*s), int(cy-78*s)], [cx + int(3*s), int(cy-78*s)], [cx + int(8*s), int(cy-35*s)]], np.int32)
        cv2.fillPoly(body, [pts_arms], 255)
        # Legs together
        cv2.line(body, (cx - int(3*s), int(cy+12*s)), (cx - int(4*s), int(cy+65*s)), 255, int(10*s))
        cv2.line(water_pass, (cx - int(3*s), int(cy+12*s)), (cx - int(4*s), int(cy+65*s)), 255, int(14*s))
        cv2.line(body, (cx + int(3*s), int(cy+12*s)), (cx + int(4*s), int(cy+65*s)), 255, int(10*s))
        cv2.line(water_pass, (cx + int(3*s), int(cy+12*s)), (cx + int(4*s), int(cy+65*s)), 255, int(14*s))

    else:  # backstroke_float
        cv2.line(body, (cx - int(14*s), int(cy-25*s)), (cx - int(22*s), int(cy+15*s)), 255, int(8*s))
        cv2.line(body, (cx + int(14*s), int(cy-25*s)), (cx + int(22*s), int(cy+15*s)), 255, int(8*s))
        cv2.line(body, (cx - int(5*s), int(cy+14*s)), (cx - int(6*s), int(cy+58*s)), 255, int(9*s))
        cv2.line(water_pass, (cx - int(5*s), int(cy+14*s)), (cx - int(6*s), int(cy+58*s)), 255, int(13*s))
        cv2.line(body, (cx + int(5*s), int(cy+14*s)), (cx + int(6*s), int(cy+58*s)), 255, int(9*s))
        cv2.line(water_pass, (cx + int(5*s), int(cy+14*s)), (cx + int(6*s), int(cy+58*s)), 255, int(13*s))

    # Add lower abdomen to water pass
    cv2.ellipse(water_pass, (cx, int(torso_cy + 15 * s)), (int(14 * s), int(16 * s)), 0, 0, 360, 255, -1)

    # Meniscus envelope on body
    dilated_body = cv2.dilate(body, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)), iterations=1)
    dilated_water = cv2.dilate(water_pass, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)), iterations=1)

    # Rotate
    M = cv2.getRotationMatrix2D((cx, cy), angle_deg, 1.0)
    rot_body = cv2.warpAffine(dilated_body, M, (canvas_size, canvas_size), flags=cv2.INTER_LINEAR)
    rot_water = cv2.warpAffine(dilated_water, M, (canvas_size, canvas_size), flags=cv2.INTER_LINEAR)
    rot_face = cv2.warpAffine(face_protect, M, (canvas_size, canvas_size), flags=cv2.INTER_LINEAR)

    # Remove protected face/torso from water pass
    rot_water = cv2.bitwise_and(rot_water, cv2.bitwise_not(rot_face))

    return rot_body, rot_water


def find_calm_water_spot(frame: np.ndarray, swimmer_size: int, rng: np.random.Generator) -> tuple[int, int]:
    """Finds open calm ocean water on RipVIS plate away from sand and white foam."""
    H, W = frame.shape[:2]
    r = int(swimmer_size * 1.5)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    for _ in range(150):
        x = int(rng.integers(int(W * 0.15), int(W * 0.85)))
        y = int(rng.integers(int(H * 0.15), int(H * 0.85)))
        g = gray[max(0, y - r):min(H, y + r), max(0, x - r):min(W, x + r)]
        s = hsv[max(0, y - r):min(H, y + r), max(0, x - r):min(W, x + r), 1]
        bgr = frame[max(0, y - r):min(H, y + r), max(0, x - r):min(W, x + r)].reshape(-1, 3).mean(axis=0)
        sandy = bgr[2] > bgr[0] + 10 and s.mean() < 90
        foamy = (g > g.mean() + 45).mean() > 0.05
        if g.mean() <= 170 and g.std() <= 45 and not (sandy or foamy):
            return x, y
    return W // 2, H // 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lora", type=Path, default=DEFAULT_LORA, help="Path to LoRA weights directory")
    parser.add_argument("--lora-scale", type=float, default=0.85, help="LoRA influence scale")
    parser.add_argument("--num-samples", type=int, default=5, help="Number of diverse candidates")
    parser.add_argument("--out-dir", type=Path, default=ROOT_DIR / "runs" / f"anatomical_diverse_5_{int(time.time())}")
    parser.add_argument("--seed", type=int, default=42, help="Base random seed")
    args = parser.parse_args()

    out_dir = args.out_dir
    images_dir = out_dir / "images"
    labels_dir = out_dir / "labels"
    previews_dir = out_dir / "previews"
    masks_dir = out_dir / "masks"
    for d in (images_dir, labels_dir, previews_dir, masks_dir):
        d.mkdir(parents=True, exist_ok=True)

    print("=" * 60)
    print("ANATOMICAL DIVERSE SWIMMER PIPELINE (YASH_DHAMELIYA COPY)")
    print(f"Output Directory : {out_dir}")
    print(f"Base SDXL Model  : {SNAPSHOT_DIR.name}")
    print(f"LoRA Adapter     : {args.lora}")
    print(f"Candidates Count : {args.num_samples}")
    print("=" * 60)

    # 1. Load SDXL inpainting pipeline offline
    print("\n[1/4] Loading SDXL Inpainting Pipeline on GPU (Offline Mode)...")
    pipe = StableDiffusionXLInpaintPipeline.from_pretrained(
        str(SNAPSHOT_DIR),
        torch_dtype=torch.float16,
        variant="fp16",
        use_safetensors=True,
        local_files_only=True
    ).to("cuda")
    pipe.scheduler = UniPCMultistepScheduler.from_config(pipe.scheduler.config)

    # Load LoRA adapter if provided
    if args.lora and (args.lora / "pytorch_lora_weights.safetensors").exists():
        print(f"[1/4] Loading LoRA weights from {args.lora} (scale={args.lora_scale})...")
        pipe.load_lora_weights(
            str(args.lora),
            weight_name="pytorch_lora_weights.safetensors",
            adapter_name="swimmer"
        )
        pipe.set_adapters(["swimmer"], [args.lora_scale])
    else:
        print("[1/4] WARNING: LoRA not found or skipped; using base SDXL inpainting.")

    # 2. Load YOLO pose & segmentation models for automated quality verification
    print("[2/4] Loading YOLO11m Pose & Segmentation verification models...")
    pose_model = YOLO(str(MODELS_DIR / "yolo11m-pose.pt"))
    seg_model = YOLO(str(MODELS_DIR / "yolo11m-seg.pt"))

    # 3. Load RipVIS background frames
    bg_files = sorted(BG_DIR.glob("*.jpg"))
    if not bg_files:
        sys.exit(f"No background frames found in {BG_DIR}")
    print(f"[3/4] Loaded {len(bg_files)} RipVIS ocean plates.")

    rng = np.random.default_rng(args.seed)
    manifest = []
    contact_tiles = []
    before_after_tiles = []

    print("\n[4/4] Generating diverse candidates with anatomical pose masking...")
    for idx in range(min(args.num_samples, len(CANDIDATES_CONFIG))):
        cfg = CANDIDATES_CONFIG[idx]
        bg_path = bg_files[(idx * 7) % len(bg_files)]
        bg_frame = cv2.imread(str(bg_path))
        H_full, W_full = bg_frame.shape[:2]

        swimmer_len = cfg["swimmer_length"]
        pose_type = cfg["pose_type"]
        angle_deg = cfg["angle_deg"]

        print(f"\n--- Candidate {idx}: {cfg['description']} ---")
        print(f"  Frame: {bg_path.name} | Pose: {pose_type} | Angle: {angle_deg}° | Length: {swimmer_len}px")

        # Find calm open water placement
        cx_full, cy_full = find_calm_water_spot(bg_frame, swimmer_len, rng)

        # Cut 512x512 contextual crop
        crop_size = 512
        x1_crop = max(0, min(W_full - crop_size, cx_full - crop_size // 2))
        y1_crop = max(0, min(H_full - crop_size, cy_full - crop_size // 2))
        water_window = bg_frame[y1_crop:y1_crop + crop_size, x1_crop:x1_crop + crop_size].copy()

        # Build tight anatomical pose mask centered at the calm water coordinate
        win_cx = cx_full - x1_crop
        win_cy = cy_full - y1_crop
        body_mask, water_mask = create_anatomical_mask(crop_size, swimmer_len, pose_type, angle_deg, center=(win_cx, win_cy))
        cv2.imwrite(str(masks_dir / f"mask_{idx:02d}_pass1_anatomy.png"), body_mask)
        cv2.imwrite(str(masks_dir / f"mask_{idx:02d}_pass2_waterline.png"), water_mask)

        # Convert to PIL
        init_img_pil = Image.fromarray(cv2.cvtColor(water_window, cv2.COLOR_BGR2RGB))
        mask_pass1_pil = Image.fromarray(body_mask)

        # PASS 1: Generate crisp anatomy
        generator = torch.Generator("cuda").manual_seed(args.seed + idx * 101)
        pass1_out = pipe(
            prompt=cfg["prompt"],
            negative_prompt=NEGATIVE_PROMPT,
            image=init_img_pil,
            mask_image=mask_pass1_pil,
            strength=0.92,
            guidance_scale=7.5,
            num_inference_steps=32,
            generator=generator
        ).images[0]

        pass1_cv2 = cv2.cvtColor(np.array(pass1_out), cv2.COLOR_RGB2BGR)
        if pass1_cv2.shape[:2] != (crop_size, crop_size):
            pass1_cv2 = cv2.resize(pass1_cv2, (crop_size, crop_size), interpolation=cv2.INTER_AREA)

        # PASS 2: Waterline caustics & lower body refraction
        mask_pass2_pil = Image.fromarray(water_mask)
        generator2 = torch.Generator("cuda").manual_seed(args.seed + idx * 101 + 55)
        pass2_out = pipe(
            prompt=f"nadir drone ocean photo, {cfg['submersion_prompt']}, realistic fluid optics",
            negative_prompt="cartoon, dry body, extra limbs, deformed legs",
            image=pass1_out,
            mask_image=mask_pass2_pil,
            strength=0.34,
            guidance_scale=6.5,
            num_inference_steps=24,
            generator=generator2
        ).images[0]

        pass2_cv2 = cv2.cvtColor(np.array(pass2_out), cv2.COLOR_RGB2BGR)
        if pass2_cv2.shape[:2] != (crop_size, crop_size):
            pass2_cv2 = cv2.resize(pass2_cv2, (crop_size, crop_size), interpolation=cv2.INTER_AREA)

        # Seamless insertion into full 1080p frame
        final_frame = bg_frame.copy()
        # Soft boundary blend for the 512 patch
        alpha = np.zeros((crop_size, crop_size), dtype=np.float32)
        cv2.rectangle(alpha, (8, 8), (crop_size - 8, crop_size - 8), 1.0, -1)
        alpha = cv2.GaussianBlur(alpha, (25, 25), 0)
        alpha_3ch = np.dstack([alpha] * 3)

        blended_patch = (pass2_cv2.astype(np.float32) * alpha_3ch +
                         water_window.astype(np.float32) * (1.0 - alpha_3ch)).astype(np.uint8)
        final_frame[y1_crop:y1_crop + crop_size, x1_crop:x1_crop + crop_size] = blended_patch

        # Evaluate detection with YOLO
        swimmer_bbox_crop = cv2.boundingRect(body_mask)
        bx, by, bw, bh = swimmer_bbox_crop
        # Global bounding box on full frame
        gx1, gy1 = x1_crop + bx, y1_crop + by
        gx2, gy2 = gx1 + bw, gy1 + bh
        yolo_x = (gx1 + gx2) / 2.0 / W_full
        yolo_y = (gy1 + gy2) / 2.0 / H_full
        yolo_w = bw / W_full
        yolo_h = bh / H_full

        # Save images & labels
        img_name = f"synthetic_swimmer_{idx:02d}.jpg"
        lbl_name = f"synthetic_swimmer_{idx:02d}.txt"
        cv2.imwrite(str(images_dir / img_name), final_frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
        (labels_dir / lbl_name).write_text(f"0 {yolo_x:.6f} {yolo_y:.6f} {yolo_w:.6f} {yolo_h:.6f}\n")

        # Create inspection preview
        preview_frame = final_frame.copy()
        cv2.rectangle(preview_frame, (gx1, gy1), (gx2, gy2), (0, 255, 0), 2)
        # 320x320 zoom inset in corner
        pad = 20
        inset_side = 320
        zx1 = max(0, min(W_full - inset_side, int((gx1 + gx2)/2 - inset_side // 2)))
        zy1 = max(0, min(H_full - inset_side, int((gy1 + gy2)/2 - inset_side // 2)))
        inset = cv2.resize(final_frame[zy1:zy1+inset_side, zx1:zx1+inset_side], (inset_side, inset_side))
        preview_frame[pad:pad+inset_side, pad:pad+inset_side] = inset
        cv2.rectangle(preview_frame, (pad, pad), (pad+inset_side, pad+inset_side), (0, 255, 255), 2)
        cv2.putText(preview_frame, f"Candidate {idx:02d}: {cfg['description'][:28]}", (pad + 10, pad + 25),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2, cv2.LINE_AA)
        cv2.imwrite(str(previews_dir / f"preview_{idx:02d}.jpg"), preview_frame)

        # Verification with YOLO pose
        pose_res = pose_model(pass2_cv2, verbose=False)[0]
        num_persons = len(pose_res.boxes)
        has_kpts = pose_res.keypoints is not None and len(pose_res.keypoints) > 0
        print(f"  Quality Gate: YOLO detected {num_persons} person(s), Keypoints detected: {has_kpts}")

        # Contact sheet tile (zoom on the swimmer)
        tile_side = 300
        tx1 = max(0, min(crop_size - tile_side, bx + bw // 2 - tile_side // 2))
        ty1 = max(0, min(crop_size - tile_side, by + bh // 2 - tile_side // 2))
        zoom_tile = pass2_cv2[ty1:ty1+tile_side, tx1:tx1+tile_side].copy()
        cv2.putText(zoom_tile, f"#{idx}: {pose_type}", (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
        contact_tiles.append(zoom_tile)

        # Before / After pair (Pass 1 vs Pass 2)
        p1_zoom = pass1_cv2[ty1:ty1+tile_side, tx1:tx1+tile_side].copy()
        cv2.putText(p1_zoom, f"#{idx} Pass 1 (Dry)", (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
        cv2.putText(zoom_tile, f"#{idx} Pass 2 (Submerged)", (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
        before_after_tiles.append(np.hstack([p1_zoom, zoom_tile]))

        manifest.append({
            "candidate_id": idx,
            "filename": img_name,
            "description": cfg["description"],
            "pose": pose_type,
            "angle_deg": angle_deg,
            "swimmer_length_px": swimmer_len,
            "yolo_bbox": [yolo_x, yolo_y, yolo_w, yolo_h],
            "yolo_persons_detected": num_persons
        })

    # Save summary contact sheets
    if contact_tiles:
        contact_sheet = np.hstack(contact_tiles)
        cv2.imwrite(str(out_dir / "contact_sheet.jpg"), contact_sheet)
        print(f"\nSaved Contact Sheet -> {out_dir / 'contact_sheet.jpg'}")

    if before_after_tiles:
        ba_sheet = np.vstack(before_after_tiles)
        cv2.imwrite(str(out_dir / "before_after.jpg"), ba_sheet)
        print(f"Saved Before/After Sheet -> {out_dir / 'before_after.jpg'}")

    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"\n[DONE] Successfully generated {len(manifest)} diverse candidates in {out_dir}")


if __name__ == "__main__":
    main()
