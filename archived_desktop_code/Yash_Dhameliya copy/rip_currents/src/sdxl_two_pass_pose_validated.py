"""Two-pass native SDXL swimmer inpainting with pose-only quality gating.

Pass one creates a complete swimmer. YOLO pose rejects disconnected anatomy but
never contributes pixels. Pass two uses a broad lower-body interaction region
and low denoising strength so SDXL generates surface water crossing the person.
No source swimmer, skeleton conditioning, person alpha, colour veil, or pasted
foreground is used.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image
from ultralytics import YOLO

from config import Config
from generate import candidate_contact_sheet
from placement import find_water_spot
from preview import make_preview
from sdxl_native_inpaint_smoke import (
    NEGATIVE,
    POSE_TEXTS,
    PROMPT_PREFIX,
    broad_edit_region,
    feathered_edit_alpha,
    load_pipe,
)


REFINE_PROMPT = (
    "same complete swimmer with natural anatomy at the ocean surface; head and shoulders above water; "
    "moving translucent waves cross the waist and thighs; hips and both legs visible beneath water with "
    "natural refraction and lower contrast; connected wake; photorealistic nadir drone photograph"
)
REFINE_NEGATIVE = (
    "dry body, floating above water, pasted person, fully underwater, missing limbs, extra limbs, "
    "fused limbs, disconnected limbs, blur, noise, illustration"
)


def pose_measurement(model: YOLO, image: np.ndarray) -> dict | None:
    result = model.predict(image, imgsz=1024, conf=0.03, device=0, verbose=False)[0]
    if result.boxes is None or not len(result.boxes) or result.keypoints is None:
        return None
    best = int(result.boxes.conf.argmax())
    box_conf = float(result.boxes.conf[best])
    if result.keypoints.conf is None:
        return None
    confidence = result.keypoints.conf[best].detach().cpu().numpy()
    points = result.keypoints.xy[best].detach().cpu().numpy()
    threshold = 0.12
    required = (5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16)
    if box_conf < 0.45 or any(confidence[index] < threshold for index in required):
        return None
    box = result.boxes.xyxy[best].detach().cpu().numpy()
    diagonal = max(1.0, float(np.hypot(box[2] - box[0], box[3] - box[1])))
    bones = ((5, 7), (7, 9), (6, 8), (8, 10),
             (11, 13), (13, 15), (12, 14), (14, 16))
    ratios = [float(np.linalg.norm(points[a] - points[b]) / diagonal) for a, b in bones]
    if min(ratios) < 0.035 or max(ratios) > 0.72:
        return None
    visible = int((confidence > threshold).sum())
    score = box_conf + float(confidence[list(required)].mean()) + visible / 34.0
    return {"box": box, "points": points, "confidence": confidence,
            "box_confidence": box_conf, "visible_keypoints": visible,
            "score": score, "bone_ratios": ratios}


def lower_body_interaction_mask(size: int, pose: dict) -> tuple[np.ndarray, dict]:
    points = pose["points"]
    shoulders = (points[5] + points[6]) * 0.5
    hips = (points[11] + points[12]) * 0.5
    knees = (points[13] + points[14]) * 0.5
    ankles = (points[15] + points[16]) * 0.5
    tail = 0.35 * knees + 0.65 * ankles
    direction = tail - shoulders
    length = float(np.linalg.norm(direction))
    if length < 1:
        direction = np.array([1.0, 0.0], np.float32)
        length = 1.0
    unit = direction / length
    center = hips + 0.30 * (tail - hips)
    angle = float(np.degrees(np.arctan2(unit[1], unit[0])))
    box = pose["box"]
    body_long = max(float(box[2] - box[0]), float(box[3] - box[1]))
    body_short = min(float(box[2] - box[0]), float(box[3] - box[1]))
    axes = (max(40, round(body_long * 0.48)),
            max(28, round(body_short * 0.70)))
    mask = np.zeros((size, size), np.uint8)
    cv2.ellipse(mask, tuple(np.round(center).astype(int)), axes, angle, 0, 360, 255, -1)
    # Include a broad waterline around the hips, while leaving the head and most
    # of the shoulder region untouched so pass two cannot replace the identity.
    hip_axes = (max(32, round(body_long * 0.30)),
                max(24, round(body_short * 0.62)))
    cv2.ellipse(mask, tuple(np.round(hips).astype(int)), hip_axes,
                angle, 0, 360, 255, -1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    return mask, {"center": np.round(center).astype(int).tolist(),
                  "angle_deg": round(angle, 2), "axes": list(axes)}


def match_water_tone(background: np.ndarray, generated: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Shift CIELAB median of generated water in the outer ring of the mask to match background."""
    ring = (mask > 0) & ~(cv2.erode(mask, np.ones((9, 9), np.uint8)) > 0)
    if not ring.any():
        return generated
    src_lab = cv2.cvtColor(background, cv2.COLOR_BGR2LAB).astype(np.float32)
    gen_lab = cv2.cvtColor(generated, cv2.COLOR_BGR2LAB).astype(np.float32)
    shift = np.median(src_lab[ring], axis=0) - np.median(gen_lab[ring], axis=0)
    shift = np.clip(shift, (-24, -14, -14), (24, 14, 14))
    matched_lab = gen_lab + shift
    return cv2.cvtColor(np.clip(matched_lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lora-path", type=Path, required=True)
    parser.add_argument("--pose-model", type=Path, required=True)
    parser.add_argument("--accepted", type=int, default=10)
    parser.add_argument("--max-attempts", type=int, default=20)
    parser.add_argument("--seed", type=int, default=108007)
    parser.add_argument("--lora-scale", type=float, default=0.20)
    parser.add_argument("--first-steps", type=int, default=40)
    parser.add_argument("--refine-steps", type=int, default=45)
    parser.add_argument("--refine-strength", type=float, default=0.34)
    parser.add_argument("--swimmer-length", type=int, default=85)
    parser.add_argument("--anatomy-only", action="store_true",
                        help="stop after pose-validated native generation; do not refine water")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    for name in ("images", "labels", "previews", "pass1", "pass2", "first_masks",
                 "waterline_masks", "rejected"):
        (args.output / name).mkdir(parents=True, exist_ok=True)

    cfg = Config()
    frames = sorted(path for path in cfg.test_frames_dir.glob("*")
                    if path.suffix.lower() in {".jpg", ".jpeg", ".png"})
    if not frames:
        raise FileNotFoundError(f"no RipVIS frames in {cfg.test_frames_dir}")
    pipe = load_pipe(args.lora_path, args.lora_scale)
    detector = YOLO(str(args.pose_model))
    rng = np.random.default_rng(args.seed)
    size = 1024
    records, candidates = [], []

    for attempt in range(args.max_attempts):
        if len(records) >= args.accepted:
            break
        frame_path = frames[attempt % len(frames)]
        frame = cv2.imread(str(frame_path))
        length = round(args.swimmer_length * (0.92 + 0.02 * (attempt % 7)))
        spot = find_water_spot(frame, length, rng, cfg.edge_margin)
        if spot is None:
            continue
        cx, cy = spot
        side = round(length / cfg.occupancy)
        height, width = frame.shape[:2]
        x0 = int(np.clip(cx - side // 2, 0, width - side))
        y0 = int(np.clip(cy - side // 2, 0, height - side))
        real_window = frame[y0:y0 + side, x0:x0 + side]
        source = cv2.resize(real_window, (size, size), interpolation=cv2.INTER_CUBIC)
        first_mask, first_mask_meta = broad_edit_region(size, rng)
        pose_name, pose_text = POSE_TEXTS[attempt % len(POSE_TEXTS)]
        prompt = f"{pose_text}. {PROMPT_PREFIX}"
        seed = args.seed + attempt * 10007
        first_pil = pipe(
            prompt=prompt, negative_prompt=NEGATIVE,
            image=Image.fromarray(cv2.cvtColor(source, cv2.COLOR_BGR2RGB)),
            mask_image=Image.fromarray(first_mask), strength=0.99,
            guidance_scale=7.0, num_inference_steps=args.first_steps,
            generator=torch.Generator("cpu").manual_seed(seed),
        ).images[0]
        first = cv2.cvtColor(np.asarray(first_pil), cv2.COLOR_RGB2BGR)
        pose = pose_measurement(detector, first)
        if pose is None:
            cv2.imwrite(str(args.output / "rejected" / f"attempt_{attempt:02d}.jpg"), first,
                        [cv2.IMWRITE_JPEG_QUALITY, 96])
            print(f"[reject {attempt}] {pose_name}: incomplete pose", flush=True)
            continue

        if args.anatomy_only:
            waterline_mask, waterline_meta = None, None
            second, second_pose = first, pose
        else:
            waterline_mask, waterline_meta = lower_body_interaction_mask(size, pose)
            second_pil = pipe(
                prompt=REFINE_PROMPT, negative_prompt=REFINE_NEGATIVE,
                image=first_pil, mask_image=Image.fromarray(waterline_mask),
                strength=args.refine_strength, guidance_scale=6.5,
                num_inference_steps=args.refine_steps,
                generator=torch.Generator("cpu").manual_seed(seed + 500003),
            ).images[0]
            second = cv2.cvtColor(np.asarray(second_pil), cv2.COLOR_RGB2BGR)
            second_pose = pose_measurement(detector, second)
            if second_pose is None:
                cv2.imwrite(str(args.output / "rejected" / f"attempt_{attempt:02d}_pass2.jpg"), second,
                            [cv2.IMWRITE_JPEG_QUALITY, 96])
                print(f"[reject {attempt}] {pose_name}: refinement lost anatomy", flush=True)
                continue

        index = len(records)
        cv2.imwrite(str(args.output / "pass1" / f"candidate_{index:02d}.jpg"), first,
                    [cv2.IMWRITE_JPEG_QUALITY, 96])
        if not args.anatomy_only:
            cv2.imwrite(str(args.output / "pass2" / f"candidate_{index:02d}.jpg"), second,
                        [cv2.IMWRITE_JPEG_QUALITY, 96])
        cv2.imwrite(str(args.output / "first_masks" / f"candidate_{index:02d}.png"), first_mask)
        if waterline_mask is not None:
            cv2.imwrite(str(args.output / "waterline_masks" / f"candidate_{index:02d}.png"), waterline_mask)

        edited = cv2.resize(second, (side, side), interpolation=cv2.INTER_AREA)
        mask_small = cv2.resize(first_mask, (side, side), interpolation=cv2.INTER_NEAREST)
        edited_matched = match_water_tone(real_window, edited, mask_small)
        alpha = feathered_edit_alpha(first_mask, side)
        native_edit = np.clip(edited_matched.astype(np.float32) * alpha
                              + real_window.astype(np.float32) * (1.0 - alpha),
                              0, 255).astype(np.uint8)
        result = frame.copy()
        result[y0:y0 + side, x0:x0 + side] = native_edit
        bbox = (cx - length // 2, cy - round(length * 0.30),
                cx + length // 2, cy + round(length * 0.30))
        cv2.imwrite(str(args.output / "images" / f"candidate_{index:02d}.jpg"), result,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])

        # Export YOLO bounding box label (class 0, normalized x_center, y_center, width, height)
        fh, fw = frame.shape[:2]
        bx1, by1, bx2, by2 = bbox
        bx_c, by_c = (bx1 + bx2) / (2.0 * fw), (by1 + by2) / (2.0 * fh)
        bw_n, bh_n = (bx2 - bx1) / float(fw), (by2 - by1) / float(fh)
        (args.output / "labels" / f"candidate_{index:02d}.txt").write_text(
            f"0 {bx_c:.6f} {by_c:.6f} {bw_n:.6f} {bh_n:.6f}\n")

        stage_label = "anatomy-only SDXL" if args.anatomy_only else "two-pass SDXL"
        preview = make_preview(result, bbox,
                               f"{stage_label} {pose_name} | seed {seed} | pose validated")
        cv2.imwrite(str(args.output / "previews" / f"candidate_{index:02d}.jpg"), preview,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        candidates.append((result, bbox, -second_pose["score"], seed))
        records.append({
            "candidate": index, "attempt": attempt, "seed": seed,
            "pose": pose_name, "frame": frame_path.name,
            "pass1_pose_score": round(pose["score"], 4),
            "pass2_pose_score": round(second_pose["score"], 4),
            "pass2_visible_keypoints": second_pose["visible_keypoints"],
            "first_mask": first_mask_meta, "waterline_mask": waterline_meta,
        })
        print(f"[accept {index}] attempt={attempt} {pose_name} "
              f"pose={second_pose['score']:.3f}", flush=True)

    if not records:
        raise RuntimeError("no pose-complete candidates were produced")
    cv2.imwrite(str(args.output / "contact_sheet.jpg"),
                candidate_contact_sheet(candidates, candidates[0][1]),
                [cv2.IMWRITE_JPEG_QUALITY, 95])
    (args.output / "manifest.json").write_text(json.dumps({
        "pipeline": ("anatomy-only native SDXL inpaint with YOLO pose rejection"
                     if args.anatomy_only else
                     "two-pass native SDXL inpaint with YOLO pose rejection"),
        "lora_path": str(args.lora_path), "pose_model": str(args.pose_model),
        "controlnet": None, "openpose": False, "copied_swimmer": False,
        "artificial_submersion": False,
        "anatomy_only": args.anatomy_only,
        "pass2": {"strength": args.refine_strength,
                  "prompt": REFINE_PROMPT,
                  "mask": "broad lower-body interaction ellipse derived from pose bbox"},
        "accepted": len(records), "attempted": min(args.max_attempts, attempt + 1),
        "candidates": records,
    }, indent=2))
    print(f"[done] accepted {len(records)} of {attempt + 1} attempts in {args.output}", flush=True)


if __name__ == "__main__":
    main()
