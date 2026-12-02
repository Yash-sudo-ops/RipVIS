"""Render a frozen evaluation manifest with one SDXL-inpaint LoRA.

One-pass native inpainting, no refine pass, no post-processing beyond restoring
the real RipVIS pixels outside the edit region.

``--mask-mode ellipse``     the earlier broad-ellipse pipeline (the baseline).
``--mask-mode silhouette``  a person-shaped inpaint region: a real swimmer silhouette
                            plus its wake ring, rotated / flipped / scaled.  It is
                            geometry only; SDXL generates every swimmer pixel.  The
                            silhouette also yields the YOLO bbox and polygon labels.

``--two-stage`` adds a controlled-submersion pass: after the anatomy pass, the body
axis (head -> feet) is read from the generated swimmer (pose model, silhouette area
as fallback) and SDXL inpaints only the lower part of the body behind a wavy
waterline, at low strength, so water visibly crosses the hips and legs.  Pixels
outside that mask keep the anatomy pass exactly.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image

from preview import make_preview
from sdxl_native_inpaint_smoke import (NEGATIVE, broad_edit_region,
                                       feathered_edit_alpha, load_pipe)

TRAINING_STYLE = ("Real photograph of a person partly submerged while swimming, visible body above "
                  "the water and other parts seen through or covered by real water, water visibly "
                  "crossing the body.")


DRONE_STYLE = ("Drone photograph from above of one adult swimming in open water, "
               "body partly covered by the water surface and ripples.")


WATER_PROMPT = ("same swimmer, same pose and connected anatomy; head and upper body just above the "
                "water; translucent ocean water covers the hips and legs, the legs seen through the "
                "water with refraction and lower contrast; ripples and a small wake crossing the body; "
                "photorealistic aerial drone photo")
HEAD_KEYPOINTS, SHOULDER_KEYPOINTS = (0, 1, 2, 3, 4), (5, 6)
FOOT_KEYPOINT_GROUPS = ((15, 16), (13, 14), (11, 12))


def body_axis(tight_canvas: np.ndarray, generated_bgr: np.ndarray | None, detector) -> dict:
    """Head -> feet axis of the swimmer in canvas coordinates.

    Preferred: head/shoulder and ankle/knee/hip keypoints of the *generated* swimmer.
    Fallback: principal axis of the silhouette, head at the end with more area
    (head + shoulders + arms are wider than the legs).
    """
    ys, xs = np.nonzero(tight_canvas)
    points = np.stack([xs, ys], 1).astype(np.float32)
    mean = points.mean(0)
    eigenvalues, eigenvectors = np.linalg.eigh(np.cov((points - mean).T))
    axis = eigenvectors[:, 1]
    projection = (points - mean) @ axis
    if (projection > 0).sum() > (projection < 0).sum():
        axis = -axis
    method = "silhouette_area"
    if detector is not None and generated_bgr is not None:
        result = detector.predict(generated_bgr, device="cpu", imgsz=640, conf=0.05,
                                  verbose=False)[0]
        if result.keypoints is not None and len(result.boxes):
            best, best_score = None, 0.0
            for index in range(len(result.boxes)):
                x0, y0, x1, y1 = result.boxes.xyxy[index].tolist()
                inside = tight_canvas[int(np.clip((y0 + y1) / 2, 0, tight_canvas.shape[0] - 1)),
                                      int(np.clip((x0 + x1) / 2, 0, tight_canvas.shape[1] - 1))] > 0
                score = float(result.boxes.conf[index]) * (2.0 if inside else 1.0)
                if score > best_score:
                    best, best_score = index, score
            if best is not None:
                xy = result.keypoints.xy[best].cpu().numpy()
                conf = result.keypoints.conf[best].cpu().numpy()
                valid = lambda ids: [xy[k] for k in ids if conf[k] > 0.3 and xy[k].any()]
                head = valid(HEAD_KEYPOINTS) or valid(SHOULDER_KEYPOINTS)
                feet = next((valid(ids) for ids in FOOT_KEYPOINT_GROUPS if valid(ids)), [])
                if head and feet:
                    head_point, feet_point = np.mean(head, 0), np.mean(feet, 0)
                    span = feet_point - head_point
                    length = float(projection.max() - projection.min())
                    if np.linalg.norm(span) > 0.3 * length:
                        candidate = span / np.linalg.norm(span)
                        if abs(float(candidate @ axis)) > 0.5:
                            axis, method = candidate.astype(np.float32), "pose_keypoints"
    projection = (points - mean) @ axis
    return {"mean": mean.tolist(), "axis": axis.tolist(), "s0": float(np.percentile(projection, 1)),
            "s1": float(np.percentile(projection, 99)), "method": method}


def waterline_mask(tight_canvas: np.ndarray, body: dict, rng: np.random.Generator,
                   start_frac: float, dilate_frac: float = 0.18) -> np.ndarray:
    """Lower part of the body behind a wavy waterline, plus local wake room."""
    size = tight_canvas.shape[0]
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    dx, dy = xx - body["mean"][0], yy - body["mean"][1]
    ux, uy = body["axis"]
    along, across = dx * ux + dy * uy, -dx * uy + dy * ux
    length = body["s1"] - body["s0"]
    phase = float(rng.uniform(0, 2 * np.pi))
    wave = (0.05 * length * np.sin(2 * np.pi * across / (0.45 * length) + phase)
            + 0.02 * length * np.sin(2 * np.pi * across / (0.17 * length) - phase))
    below = along >= body["s0"] + start_frac * length + wave
    grow = max(3, round(dilate_frac * length))
    body_zone = cv2.dilate(tight_canvas, cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (2 * grow + 1, 2 * grow + 1))) > 0
    mask = (below & body_zone).astype(np.uint8) * 255
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE,
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))


def silhouette_masks(bank: list[dict], rng: np.random.Generator, size: int,
                     target_long: float) -> tuple[np.ndarray, np.ndarray, dict]:
    """Warp one bank silhouette (tight + water ring) onto a size x size canvas."""
    item = bank[int(rng.integers(len(bank)))]
    tight = cv2.imread(item["tight_mask_path"], cv2.IMREAD_GRAYSCALE)
    water = cv2.imread(item["mask_path"], cv2.IMREAD_GRAYSCALE)
    ys, xs = np.where(tight > 0)
    centroid = (float(xs.mean()), float(ys.mean()))
    long_side = max(xs.max() - xs.min() + 1, ys.max() - ys.min() + 1)
    scale = target_long / long_side
    angle = float(rng.uniform(0, 360))
    flip = bool(rng.integers(2))
    jitter = rng.uniform(-0.03, 0.03, 2) * size
    matrix = cv2.getRotationMatrix2D(centroid, angle, scale)
    if flip:
        matrix[0] *= -1
    # Map the centroid to the canvas centre (plus jitter) after rotate/scale.
    centre = np.array([size / 2 + jitter[0], size / 2 + jitter[1]])
    mapped = matrix @ np.array([centroid[0], centroid[1], 1.0])
    matrix[:, 2] += centre - mapped
    warp = lambda m: (cv2.warpAffine(m, matrix, (size, size), flags=cv2.INTER_LINEAR) >= 128
                      ).astype(np.uint8) * 255
    return warp(water), warp(tight), {"bank_item": item["filename"], "angle_deg": round(angle, 1),
                                      "flip": flip, "scale": round(scale, 3)}


def elongation(item: dict) -> float:
    """Long / short side of the silhouette's min-area rectangle (1 = blob)."""
    tight = cv2.imread(item["tight_mask_path"], cv2.IMREAD_GRAYSCALE)
    points = cv2.findNonZero((tight >= 128).astype(np.uint8))
    (_, _), (w, h), _ = cv2.minAreaRect(points)
    return max(w, h) / max(1.0, min(w, h))


def yolo_labels(tight_canvas: np.ndarray, side: int, window: tuple[int, int],
                frame_shape: tuple[int, int]):
    """YOLO bbox line and polygon line for the generated swimmer, frame coordinates."""
    mask = cv2.resize(tight_canvas, (side, side), interpolation=cv2.INTER_AREA) >= 128
    ys, xs = np.where(mask)
    if len(xs) == 0:
        return None, None, None
    x0, y0 = window
    height, width = frame_shape
    bx0, bx1, by0, by1 = xs.min() + x0, xs.max() + 1 + x0, ys.min() + y0, ys.max() + 1 + y0
    bbox_line = (f"0 {(bx0 + bx1) / 2 / width:.6f} {(by0 + by1) / 2 / height:.6f} "
                 f"{(bx1 - bx0) / width:.6f} {(by1 - by0) / height:.6f}")
    contours, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contour = max(contours, key=cv2.contourArea)
    contour = cv2.approxPolyDP(contour, 0.8, True).reshape(-1, 2)
    poly = " ".join(f"{(x + x0) / width:.6f} {(y + y0) / height:.6f}" for x, y in contour)
    return bbox_line, f"0 {poly}", (int(bx0), int(by0), int(bx1), int(by1))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--lora-path", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lora-scale", type=float, default=0.9)
    parser.add_argument("--strength", type=float, default=0.99)
    parser.add_argument("--steps", type=int, default=40)
    parser.add_argument("--mask-mode", choices=("ellipse", "silhouette"), default="ellipse")
    parser.add_argument("--mask-bank", type=Path, default=None,
                        help="selected-pairs manifest.json supplying silhouettes (silhouette mode)")
    parser.add_argument("--bank-min-elongation", type=float, default=1.7)
    parser.add_argument("--bank-max-fill", type=float, default=0.45,
                        help="keep a silhouette if it is elongated or sparse (spread limbs); "
                             "drops blob-like head-and-shoulders portraits")
    parser.add_argument("--one-person-guard", action="store_true",
                        help="state 'exactly one person' in the prompt and reject duplicates in the negative prompt")
    parser.add_argument("--no-vest", action="store_true",
                        help="add life jacket / helmet / neon colours to the negative prompt")
    parser.add_argument("--ring-frac", type=float, default=None,
                        help="anatomy-pass mask = silhouette dilated by this fraction of its length "
                             "(default: the wake ring stored with the bank item)")
    parser.add_argument("--neutral-prompt", action="store_true",
                        help="drop the stroke/pose text; the silhouette already fixes the pose")
    parser.add_argument("--two-stage", action="store_true",
                        help="add the controlled-submersion waterline pass")
    parser.add_argument("--waterline-strength", type=float, default=0.45)
    parser.add_argument("--submerge-start-min", type=float, default=0.38,
                        help="waterline position along the body, 0 = head, 1 = feet")
    parser.add_argument("--submerge-start-max", type=float, default=0.52)
    parser.add_argument("--pose-detector", type=Path, default=Path("models/yolo11m-pose.pt"))
    parser.add_argument("--prompt-style", choices=("manifest", "training", "drone"), default="manifest",
                        help="training: pose text + the caption style the LoRA was trained on")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    if not (args.lora_path / "pytorch_lora_weights.safetensors").is_file():
        raise FileNotFoundError(args.lora_path)
    spec = json.loads(args.manifest.read_text())
    if args.mask_mode == "silhouette" and args.mask_bank is None:
        parser.error("--mask-mode silhouette needs --mask-bank")
    bank = (json.loads(args.mask_bank.read_text())["items"] if args.mask_bank else [])
    if bank:
        # The blob filter targets Desktop portraits; drone crops are all top-down views.
        bank = [item for item in bank if item.get("role") == "core_real_drone"
                or item["silhouette_fill"] <= args.bank_max_fill
                or elongation(item) >= args.bank_min_elongation]
        if not bank:
            parser.error("no silhouette in the bank passes the shape filter")
        print(f"[bank] {len(bank)} full-body silhouettes", flush=True)
    if args.two_stage and args.mask_mode != "silhouette":
        parser.error("--two-stage needs --mask-mode silhouette (it uses the silhouette's body axis)")
    for name in ("images", "native_inpaint_outputs", "edit_regions", "source_windows",
                 "labels_bbox", "labels_seg", "previews", "tight_masks", "waterline_masks", "anatomy_pass_outputs"):
        (args.output / name).mkdir(parents=True)
    detector = None
    if args.two_stage:
        from ultralytics import YOLO
        detector = YOLO(str(args.pose_detector))
    pipe = load_pipe(args.lora_path, args.lora_scale)
    size = spec["generation_size"]
    records, tiles = [], []
    for case in spec["cases"]:
        frame = cv2.imread(str(Path(spec["frames_dir"]) / case["frame"]))
        cx, cy = case["center"]
        side = round(case["swimmer_length_px"] / spec["occupancy"])
        height, width = frame.shape[:2]
        x0 = int(np.clip(cx - side // 2, 0, width - side))
        y0 = int(np.clip(cy - side // 2, 0, height - side))
        real_window = frame[y0:y0 + side, x0:x0 + side]
        source = cv2.resize(real_window, (size, size), interpolation=cv2.INTER_CUBIC)
        mask_rng = np.random.default_rng(case["mask_seed"])
        tight_canvas = None
        if args.mask_mode == "silhouette":
            edit_region, tight_canvas, mask_record = silhouette_masks(
                bank, mask_rng, size, spec["occupancy"] * size)
            if args.ring_frac is not None:
                grow = max(2, round(args.ring_frac * spec["occupancy"] * size))
                edit_region = cv2.dilate(tight_canvas, cv2.getStructuringElement(
                    cv2.MORPH_ELLIPSE, (2 * grow + 1, 2 * grow + 1)))
        else:
            edit_region, mask_record = broad_edit_region(size, mask_rng)
        prompt = case["prompt"]
        if args.prompt_style in ("training", "drone"):
            style = TRAINING_STYLE if args.prompt_style == "training" else DRONE_STYLE
            prompt = f"{prompt.split('. ')[0]}. {style}"
        if args.neutral_prompt:
            prompt = DRONE_STYLE
        negative = NEGATIVE
        if args.one_person_guard:
            prompt = f"Exactly one person, a single swimmer. {prompt}"
            negative = (f"{NEGATIVE}, two people, multiple people, group, twins, second person, "
                        "extra head, extra arms, extra legs, reflection of a person")
        if args.no_vest:
            negative = f"{negative}, life jacket, life vest, helmet, neon green, neon orange"
        generated_pil = pipe(
            prompt=prompt, negative_prompt=negative,
            image=Image.fromarray(cv2.cvtColor(source, cv2.COLOR_BGR2RGB)),
            mask_image=Image.fromarray(edit_region), strength=args.strength,
            guidance_scale=7.0, num_inference_steps=args.steps,
            generator=torch.Generator("cpu").manual_seed(case["seed"]),
        ).images[0]
        generated = cv2.cvtColor(np.asarray(generated_pil), cv2.COLOR_RGB2BGR)
        stem = f"case_{case['case']:02d}"
        anatomy_pass = generated
        body_record, final_region = None, edit_region
        if tight_canvas is not None:
            body = body_axis(tight_canvas, anatomy_pass if args.two_stage else None, detector)
            body_record = {**body, "start_frac": None}
            if args.two_stage:
                water_rng = np.random.default_rng(case["mask_seed"] + 7)
                start = float(water_rng.uniform(args.submerge_start_min, args.submerge_start_max))
                body_record["start_frac"] = round(start, 3)
                water_mask = waterline_mask(tight_canvas, body, water_rng, start)
                cv2.imwrite(str(args.output / "waterline_masks" / f"{stem}.png"), water_mask)
                if np.any(water_mask):
                    refined_pil = pipe(
                        prompt=WATER_PROMPT, negative_prompt=(
                            f"{negative}, dry legs, legs above water, entire body above water"),
                        image=generated_pil, mask_image=Image.fromarray(water_mask),
                        strength=args.waterline_strength, guidance_scale=6.5,
                        num_inference_steps=args.steps,
                        generator=torch.Generator("cpu").manual_seed(case["seed"] + 500003),
                    ).images[0]
                    refined = cv2.cvtColor(np.asarray(refined_pil), cv2.COLOR_RGB2BGR)
                    blend = cv2.GaussianBlur(water_mask.astype(np.float32) / 255.0,
                                             (0, 0), 3.0)[..., None]
                    # Outside the waterline mask the anatomy pass is kept exactly (no VAE drift).
                    generated = np.clip(refined.astype(np.float32) * blend
                                        + anatomy_pass.astype(np.float32) * (1 - blend),
                                        0, 255).astype(np.uint8)
                    final_region = np.maximum(edit_region, water_mask)
        edited = cv2.resize(generated, (side, side), interpolation=cv2.INTER_AREA)
        alpha = feathered_edit_alpha(final_region, side)
        native = np.clip(edited.astype(np.float32) * alpha
                         + real_window.astype(np.float32) * (1 - alpha), 0, 255).astype(np.uint8)
        result = frame.copy()
        result[y0:y0 + side, x0:x0 + side] = native
        cv2.imwrite(str(args.output / "images" / f"{stem}.jpg"), result, [cv2.IMWRITE_JPEG_QUALITY, 95])
        cv2.imwrite(str(args.output / "native_inpaint_outputs" / f"{stem}.jpg"), generated,
                    [cv2.IMWRITE_JPEG_QUALITY, 96])
        if tight_canvas is not None:
            cv2.imwrite(str(args.output / "tight_masks" / f"{stem}.png"), tight_canvas)
        if args.two_stage:
            cv2.imwrite(str(args.output / "anatomy_pass_outputs" / f"{stem}.jpg"), anatomy_pass,
                        [cv2.IMWRITE_JPEG_QUALITY, 96])
        cv2.imwrite(str(args.output / "edit_regions" / f"{stem}.png"), edit_region)
        cv2.imwrite(str(args.output / "source_windows" / f"{stem}.jpg"), source,
                    [cv2.IMWRITE_JPEG_QUALITY, 96])
        label_box = None
        if tight_canvas is not None:
            bbox_line, seg_line, label_box = yolo_labels(tight_canvas, side, (x0, y0), (height, width))
            if bbox_line:
                (args.output / "labels_bbox" / f"{stem}.txt").write_text(bbox_line + "\n")
                (args.output / "labels_seg" / f"{stem}.txt").write_text(seg_line + "\n")
                cv2.imwrite(str(args.output / "previews" / f"{stem}.jpg"),
                            make_preview(result, label_box, f"{stem} label"),
                            [cv2.IMWRITE_JPEG_QUALITY, 95])
        records.append({**case, "prompt_used": prompt, "mask": mask_record,
                        "window": [x0, y0, side], "label_bbox_xyxy": label_box,
                        "body": body_record})
        tile = cv2.resize(generated, (320, 320), interpolation=cv2.INTER_AREA)
        cv2.putText(tile, f"{stem} {case['pose_name']} {case['swimmer_length_px']}px",
                    (4, 14), cv2.FONT_HERSHEY_SIMPLEX, .4, (0, 255, 255), 1, cv2.LINE_AA)
        tiles.append(tile)
        print(f"[{stem}] {case['frame']} len={case['swimmer_length_px']} pose={case['pose_name']}", flush=True)
    while len(tiles) % 5:
        tiles.append(np.zeros_like(tiles[0]))
    cv2.imwrite(str(args.output / "contact_sheet.jpg"),
                np.vstack([np.hstack(tiles[i:i + 5]) for i in range(0, len(tiles), 5)]),
                [cv2.IMWRITE_JPEG_QUALITY, 92])
    (args.output / "run.json").write_text(json.dumps({
        "lora_path": str(args.lora_path), "lora_scale": args.lora_scale,
        "strength": args.strength, "steps": args.steps, "mask_mode": args.mask_mode,
        "one_person_guard": args.one_person_guard, "no_vest": args.no_vest,
        "ring_frac": args.ring_frac, "neutral_prompt": args.neutral_prompt,
        "two_stage": args.two_stage, "waterline_strength": args.waterline_strength, "prompt_style": args.prompt_style,
        "manifest": str(args.manifest), "cases": records}, indent=2) + "\n")
    print(f"[done] {len(records)} cases -> {args.output}", flush=True)


if __name__ == "__main__":
    main()
