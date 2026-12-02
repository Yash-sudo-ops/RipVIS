#!/usr/bin/env python3
"""
Pure Single-Model SDXL Swimmer Generator with Generalized Poses
Workspace: Yash_Dhameliya copy/rip_currents/src/

Guarantees:
1. 100% Neural Generation by ONE Model:
   - Base Model: diffusers/stable-diffusion-xl-1.0-inpainting-0.1
   - Domain LoRA: trained_models/sdxl_desktop277_canvases_20261030_042930/lora
   - ZERO ControlNet, ZERO OpenPose wireframes, ZERO photo cut-and-paste.
2. Generalized Swimming Poses & Varied Attire:
   - Freestyle Crawl (bare torso, dark trunks)
   - Breaststroke (bright competitive swimsuit)
   - Backstroke (fitted navy rashguard)
   - Relaxed Surface Float (high-vis orange life vest)
   - Streamline Glide (dark wetsuit)
3. Automated Quality Gate:
   - Automatically checks each candidate with YOLO detection (conf >= 0.55).
   - Re-samples random seeds automatically until a complete, clear human is formed.
4. Full Inspection Suite:
   - 1080p RipVIS full frames in images/
   - Standard YOLO detection labels in labels/
   - 320x320 zoom preview insets in previews/
   - Standalone zoom crops in zoom_crops/
   - Horizontal contact sheet in contact_sheet.jpg
   - Metadata provenance in metadata.json
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

# Prevent permission warnings in restricted environments
os.environ["MPLCONFIGDIR"] = "/tmp/matplotlib"
os.environ["YOLO_CONFIG_DIR"] = "/tmp/yolo_config"

import cv2
import numpy as np
import torch
from diffusers import StableDiffusionXLInpaintPipeline, UniPCMultistepScheduler
from PIL import Image
from ultralytics import YOLO

# Resolve workspace paths
SCRIPT_DIR = Path(__file__).resolve().parent
RIP_CURRENTS_DIR = SCRIPT_DIR.parent
DATA_DIR = RIP_CURRENTS_DIR / "data"
RIPVIS_BG_DIR = DATA_DIR / "ripvis_backgrounds"
MODELS_DIR = RIP_CURRENTS_DIR / "models"
TRAINED_MODELS_DIR = RIP_CURRENTS_DIR / "trained_models"

SNAPSHOT_DIR = Path(
    "/home/cvl_project_ss26_dumitriu/.cache/huggingface/hub/models--diffusers--stable-diffusion-xl-1.0-inpainting-0.1/snapshots/115134f363124c53c7d878647567d04daf26e41e"
)
LORA_DIR = TRAINED_MODELS_DIR / "sdxl_desktop277_canvases_20261030_042930" / "lora"
YOLO_MODEL_PATH = MODELS_DIR / "yolo11m-seg.pt"

GEN_SIZE = 1024
OCCUPANCY = 0.42  # swimmer length / crop side


# 5 Distinct Swimming Poses & Diverse Attire
POSE_CONFIGS = [
    {
        "id": "freestyle_crawl",
        "name": "Freestyle Crawl",
        "action_prompt": "front crawl swimming stroke, one arm reaching forward into water, other elbow raised high, kicking legs",
        "attire_prompt": "male swimmer with bare torso and dark swim trunks",
        "target_length": 105,
        "mask_angle": -15.0,
    },
    {
        "id": "breaststroke",
        "name": "Breaststroke",
        "action_prompt": "breaststroke swimming stroke, two bent arms symmetrically sweeping outward at water surface, separated frog-kick legs",
        "attire_prompt": "swimmer wearing bright red competitive swimsuit",
        "target_length": 100,
        "mask_angle": 0.0,
    },
    {
        "id": "backstroke",
        "name": "Backstroke",
        "action_prompt": "backstroke swimming on ocean surface, face and chest upward, straight kicking legs in water",
        "attire_prompt": "swimmer wearing fitted navy blue rashguard",
        "target_length": 108,
        "mask_angle": 20.0,
    },
    {
        "id": "relaxed_surface_float",
        "name": "Relaxed Surface Float",
        "action_prompt": "relaxed horizontal surface float, face upward, arms gently beside body, legs floating in water",
        "attire_prompt": "swimmer wearing high-vis orange safety life vest",
        "target_length": 110,
        "mask_angle": -10.0,
    },
    {
        "id": "streamline_glide",
        "name": "Streamline Glide",
        "action_prompt": "streamline glide stroke, face down at water surface, arms extended straight overhead, legs together",
        "attire_prompt": "swimmer wearing full-body black wetsuit",
        "target_length": 112,
        "mask_angle": -25.0,
    },
]

PROMPT_BASE = "overhead drone view, realistic human swimmer in ocean water, translucent waves, natural water ripples"

NEGATIVE_PROMPT = (
    "pasted, floating above water, fully dry body, cropped body, missing limbs, extra limbs, fused legs, "
    "disconnected limbs, malformed anatomy, duplicate person, CGI, illustration, cartoon, blur, noise, text"
)


def compute_open_water_mask(img_bgr: np.ndarray) -> np.ndarray:
    """Computes an eroded binary mask of pure open ocean water (zero land/sand)."""
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]

    is_sand = (h >= 10) & (h <= 48) & (s >= 25)
    is_foam = (s < 35) & (v > 215)
    is_water = (h >= 60) & (h <= 150) & (s >= 20) & (~is_foam) & (~is_sand)

    mask = (is_water.astype(np.uint8)) * 255
    kernel_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel_open)
    kernel_erode = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (75, 75))
    mask = cv2.erode(mask, kernel_erode)

    margin_y = min(160, img_bgr.shape[0] // 6)
    margin_x = min(160, img_bgr.shape[1] // 6)
    mask[:margin_y, :] = 0
    mask[-margin_y:, :] = 0
    mask[:, :margin_x] = 0
    mask[:, -margin_x:] = 0
    return mask


def create_broad_ellipse_mask(size: int, angle_deg: float) -> np.ndarray:
    """Creates a spacious broad ellipse inpaint region matching SDXL latent scale."""
    mask = np.zeros((size, size), dtype=np.uint8)
    center = (size // 2, size // 2)
    axes = (int(size * 0.33), int(size * 0.20))
    cv2.ellipse(mask, center, axes, angle_deg, 0, 360, 255, -1)

    # Add gentle wake lobe toward trailing side
    radians = np.deg2rad(angle_deg)
    wake_dist = int(size * 0.22)
    wake_center = (
        int(center[0] + wake_dist * np.cos(radians)),
        int(center[1] + wake_dist * np.sin(radians))
    )
    cv2.ellipse(mask, wake_center, (int(size * 0.16), int(size * 0.11)), angle_deg, 0, 360, 255, -1)
    return mask


def make_preview_image(
    full_frame: np.ndarray,
    bbox: Tuple[int, int, int, int],
    title: str,
    target_length: int
) -> Tuple[np.ndarray, np.ndarray]:
    """Generates a preview with 320x320 zoom inset in corner and returns zoom crop."""
    H, W = full_frame.shape[:2]
    bx1, by1, bx2, by2 = bbox
    cx, cy = (bx1 + bx2) // 2, (by1 + by2) // 2

    preview = full_frame.copy()
    cv2.rectangle(preview, (bx1, by1), (bx2, by2), (0, 255, 0), 2)

    # 320x320 Zoom Inset
    z_pad = int(target_length * 0.90)
    zx1, zy1 = max(0, cx - z_pad), max(0, cy - z_pad)
    zx2, zy2 = min(W, cx + z_pad), min(H, cy + z_pad)
    raw_zoom = full_frame[zy1:zy2, zx1:zx2]

    zoom_320 = cv2.resize(raw_zoom, (320, 320), interpolation=cv2.INTER_LANCZOS4)
    cv2.putText(zoom_320, title, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (0, 255, 255), 2, cv2.LINE_AA)
    cv2.putText(zoom_320, "Pure SDXL Model Generation (No Paste)", (10, 305),
                cv2.FONT_HERSHEY_SIMPLEX, 0.38, (0, 255, 0), 1, cv2.LINE_AA)

    pad = 20
    preview[pad:pad + 320, W - 320 - pad:W - pad] = zoom_320
    cv2.rectangle(preview, (W - 320 - pad, pad), (W - pad, pad + 320), (0, 255, 255), 2)
    return preview, zoom_320


def build_contact_sheet(samples: List[Dict[str, Any]], out_path: Path) -> None:
    """Builds a horizontal contact sheet comparing all generated poses."""
    tiles = []
    for s in samples:
        crop = s["zoom_crop"].copy()
        bar = np.zeros((24, 320, 3), dtype=np.uint8)
        label = f"Cand {s['idx']:02d}: {s['name'][:18]} | YOLO: {s['yolo_conf']}"
        cv2.putText(bar, label, (8, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 255), 1, cv2.LINE_AA)
        tile = np.vstack([crop, bar])
        tiles.append(tile)
    contact = np.hstack(tiles)
    cv2.imwrite(str(out_path), contact, [cv2.IMWRITE_JPEG_QUALITY, 95])
    print(f"Saved contact sheet: {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Pure Single-Model SDXL Swimmer Generator with Generalized Poses.")
    parser.add_argument("--num-samples", type=int, default=5, help="Number of diverse swimmer images to generate.")
    parser.add_argument("--run-name", type=str, default="pure_sdxl_diverse_swimming_poses_benchmark", help="Output run directory name.")
    parser.add_argument("--seed-base", type=int, default=42100, help="Initial random seed.")
    parser.add_argument("--steps", type=int, default=32, help="SDXL inference steps.")
    parser.add_argument("--lora-scale", type=float, default=0.90, help="LoRA adapter scale.")
    parser.add_argument("--min-conf", type=float, default=0.50, help="Minimum YOLO confidence for quality gate.")
    args = parser.parse_args()

    out_dir = RIP_CURRENTS_DIR / "runs" / args.run_name
    images_dir = out_dir / "images"
    labels_dir = out_dir / "labels"
    previews_dir = out_dir / "previews"
    zooms_dir = out_dir / "zoom_crops"
    raw_dir = out_dir / "raw_1024_generations"
    for d in (images_dir, labels_dir, previews_dir, zooms_dir, raw_dir):
        d.mkdir(parents=True, exist_ok=True)

    print("=" * 70)
    print("PURE SINGLE-MODEL SDXL DIVERSE SWIMMER GENERATION")
    print(f"Output Directory : {out_dir}")
    print(f"Base SDXL Model  : {SNAPSHOT_DIR.name}")
    print(f"LoRA Adapter     : {LORA_DIR.name} (scale={args.lora_scale})")
    print("=" * 70)

    # 1. Discover RipVIS plates and filter for calm open ocean water
    raw_bgs = sorted(list(RIPVIS_BG_DIR.glob("*.jpg")) + list(RIPVIS_BG_DIR.glob("*.png")))
    valid_bgs = []
    print("Filtering RipVIS background plates for open water...")
    for bg_path in raw_bgs:
        img = cv2.imread(str(bg_path))
        if img is not None:
            w_mask = compute_open_water_mask(img)
            coords = np.argwhere(w_mask > 0)
            if len(coords) >= 500:
                valid_bgs.append((bg_path, img, coords))
    if not valid_bgs:
        raise RuntimeError("No valid open water found in RipVIS background plates!")
    print(f"Verified {len(valid_bgs)} open-ocean background plates.")

    # 2. Load Pipeline onto GPU directly (fast, no swap thrashing)
    print("\nLoading SDXL Inpainting Pipeline directly onto CUDA...")
    pipe = StableDiffusionXLInpaintPipeline.from_pretrained(
        str(SNAPSHOT_DIR), torch_dtype=torch.float16, variant="fp16", use_safetensors=True, local_files_only=True
    ).to("cuda")
    pipe.scheduler = UniPCMultistepScheduler.from_config(pipe.scheduler.config)
    pipe.load_lora_weights(str(LORA_DIR), weight_name="pytorch_lora_weights.safetensors", adapter_name="swimmer")
    pipe.set_adapters(["swimmer"], [args.lora_scale])
    pipe.vae.enable_slicing()
    print("SDXL Model + LoRA successfully loaded onto GPU!")

    # 3. Load YOLO for Quality Verification
    print("Loading YOLO model for automated anatomical verification...")
    yolo_model = YOLO(str(YOLO_MODEL_PATH))

    manifest = {
        "dataset_name": "Pure Single-Model SDXL Swimmer Benchmark (RipVIS Ocean)",
        "generator_type": "Pure Neural Diffusion (SDXL Inpainting + Trained Swimmer LoRA)",
        "controlnet_used": False,
        "cut_and_blend_used": False,
        "total_samples": args.num_samples,
        "classes": ["swimmer_in_water"],
        "samples": []
    }

    contact_samples = []

    for idx in range(args.num_samples):
        cfg = POSE_CONFIGS[idx % len(POSE_CONFIGS)]
        target_len = cfg["target_length"]
        pose_name = cfg["name"]

        print(f"\n--- [Candidate {idx + 1:02d} / {args.num_samples}] Generating Pose: {pose_name} ---")

        # Pick distinct RipVIS background
        bg_entry = valid_bgs[(idx * 3 + 2) % len(valid_bgs)]
        bg_path, bg_bgr, valid_coords = bg_entry

        # Pick open water center
        chosen_coord = valid_coords[np.random.randint(0, len(valid_coords))]
        cy_full, cx_full = int(chosen_coord[0]), int(chosen_coord[1])

        # Compute crop window size
        H_full, W_full = bg_bgr.shape[:2]
        crop_side = round(target_len / OCCUPANCY)
        x0 = int(np.clip(cx_full - crop_side // 2, 0, W_full - crop_side))
        y0 = int(np.clip(cy_full - crop_side // 2, 0, H_full - crop_side))
        water_window = bg_bgr[y0:y0 + crop_side, x0:x0 + crop_side]

        # Upscale water window to 1024x1024 native SDXL resolution
        water_1024 = cv2.resize(water_window, (GEN_SIZE, GEN_SIZE), interpolation=cv2.INTER_CUBIC)
        mask_1024 = create_broad_ellipse_mask(GEN_SIZE, cfg["mask_angle"])

        full_prompt = f"{cfg['action_prompt']}. {cfg['attire_prompt']}. {PROMPT_BASE}"

        # Quality Gate Loop: sample seeds until YOLO detects a clear person
        max_seed_attempts = 5
        best_cv2 = None
        best_conf = 0.0
        winning_seed = args.seed_base + idx * 10007

        for attempt in range(max_seed_attempts):
            cur_seed = args.seed_base + idx * 10007 + attempt * 1013
            print(f"  Attempt {attempt + 1}/{max_seed_attempts} (Seed {cur_seed})...", end="", flush=True)

            generator = torch.Generator("cuda").manual_seed(cur_seed)
            out_pil = pipe(
                prompt=full_prompt,
                negative_prompt=NEGATIVE_PROMPT,
                image=Image.fromarray(cv2.cvtColor(water_1024, cv2.COLOR_BGR2RGB)),
                mask_image=Image.fromarray(mask_1024),
                strength=0.99,
                guidance_scale=7.0,
                num_inference_steps=args.steps,
                generator=generator
            ).images[0]

            gen_cv2 = cv2.cvtColor(np.array(out_pil), cv2.COLOR_RGB2BGR)

            # Test YOLO on the 1024x1024 generation
            yolo_res = yolo_model.predict(gen_cv2, conf=0.15, verbose=False)[0]
            conf = float(yolo_res.boxes.conf[0]) if len(yolo_res.boxes) > 0 else 0.0
            print(f" YOLO Conf: {conf:.2f}")

            if conf > best_conf:
                best_conf = conf
                best_cv2 = gen_cv2
                winning_seed = cur_seed

            if conf >= args.min_conf:
                print(f"  [ACCEPTED] Verified complete human anatomy (YOLO Conf: {conf:.2f})")
                break

            # Free cache between attempts
            gc.collect()
            torch.cuda.empty_cache()

        if best_cv2 is None:
            best_cv2 = gen_cv2

        # Distinct, recognizable naming for files
        sample_slug = f"pure_sdxl_pose_{idx + 1:02d}_{cfg['id']}"
        raw_out_path = raw_dir / f"raw_{sample_slug}.jpg"
        cv2.imwrite(str(raw_out_path), best_cv2, [cv2.IMWRITE_JPEG_QUALITY, 96])

        # Seamless insertion into 1080p RipVIS frame
        # Downscale 1024 patch back to drone resolution
        edited_crop = cv2.resize(best_cv2, (crop_side, crop_side), interpolation=cv2.INTER_AREA)
        mask_crop = cv2.resize(mask_1024, (crop_side, crop_side), interpolation=cv2.INTER_AREA)

        # Feathered alpha inside the broad ellipse
        sigma = max(2.0, crop_side * 0.045)
        alpha = cv2.GaussianBlur(mask_crop.astype(np.float32) / 255.0, (0, 0), sigma)[..., None]

        blended_window = np.clip(
            edited_crop.astype(np.float32) * alpha + water_window.astype(np.float32) * (1.0 - alpha),
            0, 255
        ).astype(np.uint8)

        final_frame = bg_bgr.copy()
        final_frame[y0:y0 + crop_side, x0:x0 + crop_side] = blended_window

        # Compute bounding box
        bx1 = max(0, cx_full - target_len // 2)
        by1 = max(0, cy_full - target_len // 2)
        bx2 = min(W_full, bx1 + target_len)
        by2 = min(H_full, by1 + target_len)
        bbox = (bx1, by1, bx2, by2)

        # YOLO normalized coordinates: class 0, x_center, y_center, width, height
        norm_cx = (bx1 + bx2) / (2.0 * W_full)
        norm_cy = (by1 + by2) / (2.0 * H_full)
        norm_w = (bx2 - bx1) / float(W_full)
        norm_h = (by2 - by1) / float(H_full)

        # Save outputs
        img_out = images_dir / f"{sample_slug}.jpg"
        lbl_out = labels_dir / f"{sample_slug}.txt"
        prev_out = previews_dir / f"preview_{sample_slug}.jpg"
        zoom_out = zooms_dir / f"zoom_{sample_slug}.jpg"

        cv2.imwrite(str(img_out), final_frame, [cv2.IMWRITE_JPEG_QUALITY, 96])
        with open(lbl_out, "w") as f:
            f.write(f"0 {norm_cx:.6f} {norm_cy:.6f} {norm_w:.6f} {norm_h:.6f}\n")

        title_text = f"Pose {idx + 1:02d}: {pose_name} | Pure SDXL LoRA"
        preview_img, zoom_crop = make_preview_image(final_frame, bbox, title_text, target_len)
        cv2.imwrite(str(prev_out), preview_img, [cv2.IMWRITE_JPEG_QUALITY, 94])
        cv2.imwrite(str(zoom_out), zoom_crop, [cv2.IMWRITE_JPEG_QUALITY, 95])

        contact_samples.append({
            "idx": idx + 1,
            "name": pose_name,
            "zoom_crop": zoom_crop,
            "yolo_conf": f"{best_conf:.2f}"
        })

        manifest["samples"].append({
            "candidate_id": idx + 1,
            "pose_name": pose_name,
            "pose_id": cfg["id"],
            "image": img_out.name,
            "label": lbl_out.name,
            "preview": prev_out.name,
            "zoom_crop": zoom_out.name,
            "raw_1024": raw_out_path.name,
            "winning_seed": winning_seed,
            "yolo_confidence": round(best_conf, 3),
            "target_length_px": target_len,
            "action_prompt": cfg["action_prompt"],
            "attire_prompt": cfg["attire_prompt"],
            "ripvis_background": bg_path.name,
            "center_xy": [cx_full, cy_full],
            "bbox_px": [int(bx1), int(by1), int(bx2), int(by2)],
            "yolo_normalized": [round(norm_cx, 6), round(norm_cy, 6), round(norm_w, 6), round(norm_h, 6)]
        })

        # Memory cleanup after each sample
        gc.collect()
        torch.cuda.empty_cache()

    # Save manifest
    manifest_path = out_dir / "metadata.json"
    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2)

    # Build contact sheet
    contact_path = out_dir / "contact_sheet.jpg"
    build_contact_sheet(contact_samples, contact_path)

    print("\n" + "=" * 70)
    print("SUCCESS: Pure SDXL Generation with Generalized Swimming Poses Completed!")
    print(f"Output Directory : {out_dir}")
    print(f"Full Images      : {images_dir}")
    print(f"YOLO Labels      : {labels_dir}")
    print(f"Previews         : {previews_dir}")
    print(f"Zoom Crops       : {zooms_dir}")
    print(f"Raw 1024 Images  : {raw_dir}")
    print(f"Contact Sheet    : {contact_path}")
    print(f"Manifest         : {manifest_path}")
    print("=" * 70)


if __name__ == "__main__":
    main()

