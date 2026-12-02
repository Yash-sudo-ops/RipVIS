"""Try several waterline-pass settings on the saved anatomy passes of a render_anatomy_first run.

Reuses each case's kept anatomy pass and person mask, so only the second pass is
re-run.  Writes a grid (rows = cases, columns = settings) plus the individual
outputs to a new folder, and scores each with the submersion proxy and the
person/pose check.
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

from eval_submersion import visibility
from render_anatomy_first import WATER_NEGATIVE, analyse
from render_eval_manifest import WATER_PROMPT, waterline_mask
from sdxl_native_inpaint_smoke import load_pipe

STRONG_WATER_PROMPT = ("same swimmer; a wave of foamy translucent water washes over the lower half "
                       "of the body, the hips and legs blurred, tinted green and refracted by the water; "
                       "head, shoulders and arms clear above the surface; ripples and foam crossing the "
                       "body; photorealistic aerial drone photo")

# Calibrated to the look of candidate09 test20 #17 / #19: whole body seen through
# translucent water, limbs visible below the surface, caustic light on the skin.
REFERENCE_WATER_PROMPT = ("same swimmer, same pose and connected anatomy; head and shoulders at the "
                          "surface; the body seen through translucent moving ocean water with refraction, "
                          "caustic light patterns on the skin and lower contrast; both complete arms and "
                          "both complete legs remain visible underwater; small bubbles and ripples at the "
                          "surface; photorealistic aerial drone photo")

REFERENCE_SETTINGS = {
    "r40_start15": dict(strength=0.40, start=0.15, dilate=0.30, prompt=REFERENCE_WATER_PROMPT),
    "r50_start15": dict(strength=0.50, start=0.15, dilate=0.30, prompt=REFERENCE_WATER_PROMPT),
    "r60_start25": dict(strength=0.60, start=0.25, dilate=0.30, prompt=REFERENCE_WATER_PROMPT),
    "r50_start12_wide": dict(strength=0.50, start=0.12, dilate=0.38, prompt=REFERENCE_WATER_PROMPT),
}

SETTINGS = {
    "s55_start40": dict(strength=0.55, start=0.40, dilate=0.18, prompt=WATER_PROMPT),
    "s65_start35": dict(strength=0.65, start=0.35, dilate=0.18, prompt=WATER_PROMPT),
    "s75_start35_wide": dict(strength=0.75, start=0.35, dilate=0.26, prompt=WATER_PROMPT),
    "s65_start30_strongprompt": dict(strength=0.65, start=0.30, dilate=0.22, prompt=STRONG_WATER_PROMPT),
}


def lower_upper_ratio(image: np.ndarray, tight: np.ndarray, body: dict) -> float:
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    size = image.shape[0]
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    along = (xx - body["mean"][0]) * body["axis"][0] + (yy - body["mean"][1]) * body["axis"][1]
    length = body["s1"] - body["s0"]
    inside = tight > 0
    grow = max(3, round(0.35 * length))
    zone = cv2.dilate(tight, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * grow + 1,) * 2)) > 0
    ring = zone & ~(cv2.dilate(tight, cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (2 * round(0.12 * length) + 1,) * 2)) > 0)
    water = np.median(lab[ring], axis=0)
    upper = visibility(lab, inside & (along < body["s0"] + 0.35 * length), water)
    lower = visibility(lab, inside & (along > body["s0"] + 0.65 * length), water)
    return lower / upper if upper else float("nan")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True, help="render_anatomy_first output folder")
    parser.add_argument("--lora-path", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cases", type=int, nargs="+", required=True)
    parser.add_argument("--group", choices=("default", "reference"), default="default",
                        help="reference: settings calibrated to the approved candidate09 submersion look")
    parser.add_argument("--lora-scale", type=float, default=0.9)
    parser.add_argument("--steps", type=int, default=40)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    args.output.mkdir(parents=True)
    spec = json.loads((args.run / "run.json").read_text())
    by_case = {c["case"]: c for c in spec["cases"]}
    seg, pose = YOLO("models/yolo11m-seg.pt"), YOLO("models/yolo11m-pose.pt")
    pipe = load_pipe(args.lora_path, args.lora_scale)
    settings = REFERENCE_SETTINGS if args.group == "reference" else SETTINGS
    grid_rows, scores = [], {}
    for case_id in args.cases:
        record = by_case[case_id]
        stem = f"case_{case_id:02d}"
        anatomy = cv2.imread(str(args.run / "anatomy_pass_outputs" / f"{stem}.jpg"))
        tight = cv2.imread(str(args.run / "tight_masks" / f"{stem}.png"), cv2.IMREAD_GRAYSCALE)
        edit_region = cv2.imread(str(args.run / "edit_regions" / f"{stem}.png"), cv2.IMREAD_GRAYSCALE)
        body = record["body"]
        anatomy_pil = Image.fromarray(cv2.cvtColor(anatomy, cv2.COLOR_BGR2RGB))
        base = analyse(anatomy, edit_region, seg, pose)
        row = [cv2.putText(cv2.resize(anatomy, (360, 360), interpolation=cv2.INTER_AREA),
                           f"{stem} anatomy kp={base['keypoints']}", (4, 14),
                           cv2.FONT_HERSHEY_SIMPLEX, .4, (0, 255, 255), 1, cv2.LINE_AA)]
        scores[stem] = {"anatomy_ratio": round(lower_upper_ratio(anatomy, tight, body), 3)}
        for name, cfg in settings.items():
            rng = np.random.default_rng(record["mask_seed"] + 7)
            mask = waterline_mask(tight, body, rng, cfg["start"], cfg["dilate"])
            refined_pil = pipe(
                prompt=cfg["prompt"], negative_prompt=WATER_NEGATIVE, image=anatomy_pil,
                mask_image=Image.fromarray(mask), strength=cfg["strength"], guidance_scale=6.5,
                num_inference_steps=args.steps,
                generator=torch.Generator("cpu").manual_seed(record["seed"] + 500003)).images[0]
            refined = cv2.cvtColor(np.asarray(refined_pil), cv2.COLOR_RGB2BGR)
            blend = cv2.GaussianBlur(mask.astype(np.float32) / 255.0, (0, 0), 3.0)[..., None]
            final = np.clip(refined.astype(np.float32) * blend + anatomy.astype(np.float32) * (1 - blend),
                            0, 255).astype(np.uint8)
            cv2.imwrite(str(args.output / f"{stem}_{name}.jpg"), final, [cv2.IMWRITE_JPEG_QUALITY, 95])
            check = analyse(final, np.maximum(edit_region, mask), seg, pose)
            ratio = lower_upper_ratio(final, tight, body)
            scores[stem][name] = {"people": check["n_people"], "keypoints": check["keypoints"],
                                  "ratio": round(ratio, 3)}
            tile = cv2.resize(final, (360, 360), interpolation=cv2.INTER_AREA)
            cv2.putText(tile, f"{name} p={check['n_people']} kp={check['keypoints']} r={ratio:.2f}",
                        (4, 14), cv2.FONT_HERSHEY_SIMPLEX, .38, (0, 255, 255), 1, cv2.LINE_AA)
            row.append(tile)
            print(stem, name, scores[stem][name], flush=True)
        grid_rows.append(np.hstack(row))
    cv2.imwrite(str(args.output / "grid.jpg"), np.vstack(grid_rows), [cv2.IMWRITE_JPEG_QUALITY, 90])
    (args.output / "scores.json").write_text(json.dumps(scores, indent=2) + "\n")


if __name__ == "__main__":
    main()
