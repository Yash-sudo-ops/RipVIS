"""Re-composite saved two-stage anatomy with its actual silhouette instead of a stick mask."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from config import Config
from generate import (candidate_contact_sheet, clean_subject_texture, patch_tint,
                      pose_aware_submerge, pose_submersion_opacity)
from pose_control import swimmer_controls
from preview import make_preview
from two_stage_sdxl_smoke import match_generated_water


def pose_guided_person_mask(image: np.ndarray, subject: np.ndarray,
                            interaction: np.ndarray) -> np.ndarray:
    """Recover the generated silhouette without forcing it into the pose stencil.

    The pose is only a loose search region. Sure-foreground seeds come from
    skin and dark-swimsuit colours that differ from the surrounding water.
    """
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    b, g, r = cv2.split(image.astype(np.float32))
    broad = cv2.dilate(interaction, np.ones((61, 61), np.uint8)) > 0
    water_pixels = lab[~broad]
    water_colour = (np.median(water_pixels, axis=0) if len(water_pixels)
                    else np.median(lab.reshape(-1, 3), axis=0))
    colour_distance = np.linalg.norm(lab - water_colour, axis=2)
    skin = ((r > g * 1.035 + 3) & (r > b * 1.10 + 5) &
            (r > 62) & (hsv[..., 2] > 48) & broad)
    dark_suit = ((hsv[..., 2] < 92) & (colour_distance > 20) & broad)
    distinctive = (colour_distance > 24) & broad
    seeds = (skin | dark_suit).astype(np.uint8) * 255
    seeds = cv2.morphologyEx(seeds, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    near_person = cv2.dilate(seeds, np.ones((39, 39), np.uint8)) > 0

    labels = np.full(subject.shape, cv2.GC_BGD, np.uint8)
    labels[broad] = cv2.GC_PR_BGD
    labels[distinctive & near_person] = cv2.GC_PR_FGD
    labels[seeds > 0] = cv2.GC_FGD
    if not np.any(seeds):
        labels[subject > 0] = cv2.GC_PR_FGD
        core = cv2.erode(subject, np.ones((9, 9), np.uint8))
        labels[core > 0] = cv2.GC_FGD
    bg_model = np.zeros((1, 65), np.float64)
    fg_model = np.zeros((1, 65), np.float64)
    cv2.grabCut(image, labels, None, bg_model, fg_model, 7, cv2.GC_INIT_WITH_MASK)
    foreground = np.isin(labels, (cv2.GC_FGD, cv2.GC_PR_FGD)).astype(np.uint8)
    foreground &= broad.astype(np.uint8)
    foreground = cv2.morphologyEx(foreground, cv2.MORPH_CLOSE,
                                  cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))

    # Remove water fragments: retain components that substantially overlap the
    # pose body, plus small connected hand/foot regions touching that component.
    count, components, stats, _ = cv2.connectedComponentsWithStats(foreground, 8)
    scores = []
    component_info = []
    for index in range(1, count):
        area = stats[index, cv2.CC_STAT_AREA]
        component = components == index
        seed_overlap = np.count_nonzero(component & (seeds > 0))
        skin_overlap = np.count_nonzero(component & skin)
        pose_overlap = np.count_nonzero(component & (subject > 0))
        scores.append((4.0 * seed_overlap + pose_overlap + 0.03 * area, index))
        component_info.append((index, area, seed_overlap, skin_overlap, pose_overlap))
    if not scores:
        return subject.copy()
    best = max(scores)[1]
    # Underwater limbs often become separate low-contrast components. Keep
    # every component supported by real skin pixels, plus swimsuit components
    # that overlap the pose search area. Only retaining ``best`` amputated
    # hands, ankles and complete legs.
    keep = {best}
    for index, area, seed_overlap, skin_overlap, pose_overlap in component_info:
        if area >= 18 and (skin_overlap >= 6 or (seed_overlap >= 18 and pose_overlap >= 12)):
            keep.add(index)
    mask = np.isin(components, tuple(keep)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE,
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    return mask


def depth_aware_alpha(mask: np.ndarray, opacity: np.ndarray, swimmer_length: int) -> np.ndarray:
    """Keep surface anatomy crisp while softly feathering underwater limbs."""
    base = mask.astype(np.float32) / 255.0
    crisp = cv2.GaussianBlur(base, (0, 0), max(0.45, swimmer_length * 0.006))
    soft = cv2.GaussianBlur(base, (0, 0), max(1.1, swimmer_length * 0.018))
    depth = cv2.GaussianBlur(np.clip(opacity, 0, 1), (0, 0), 0.8)
    return np.clip(crisp * (1 - depth) + soft * depth, 0, 1)[..., None]


def water_adaptive_patch_alpha(interaction: np.ndarray, water: np.ndarray,
                               swimmer_length: int) -> np.ndarray:
    """Broad, irregular soft matte for a generated swimmer-and-water patch.

    Keeping generated water around the person preserves the model's native
    meniscus and low-contrast limb edges. The alpha fades across several wave
    pixels and is subtly modulated by real-water luminance, preventing a round
    or stencil-shaped boundary.
    """
    binary = (interaction > 0).astype(np.float32)
    sigma = max(2.0, swimmer_length * 0.075)
    alpha = cv2.GaussianBlur(binary, (0, 0), sigma)
    gray = cv2.cvtColor(water, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0
    local = cv2.GaussianBlur(gray, (0, 0), max(3.0, swimmer_length * 0.10))
    wave = cv2.GaussianBlur(gray - local, (0, 0), 1.0)
    edge = (alpha > 0.02) & (alpha < 0.98)
    alpha[edge] *= np.clip(1.0 + 0.45 * wave[edge], 0.78, 1.12)
    return np.clip(alpha, 0, 1)[..., None]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--preserve-generated-water", action="store_true",
                        help="blend the generated swimmer plus its native water contact; avoids binary limb cutouts")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    for name in ("images", "previews", "masks", "water_opacity", "water_layers"):
        (args.output / name).mkdir(parents=True, exist_ok=True)

    source_manifest = json.loads((args.input / "manifest.json").read_text())
    cfg = Config()
    frame_path = cfg.test_frames_dir / source_manifest["frame"]
    frame = cv2.imread(str(frame_path))
    cx, cy = source_manifest["center"]
    swimmer_length = source_manifest["final_swimmer_length_px"]
    side = round(swimmer_length / cfg.occupancy)
    height, width = frame.shape[:2]
    x0 = int(np.clip(cx - side // 2, 0, width - side))
    y0 = int(np.clip(cy - side // 2, 0, height - side))
    window = frame[y0:y0 + side, x0:x0 + side]

    size = source_manifest["generation_size"]
    candidates, records = [], []
    for index, anatomy_path in enumerate(sorted((args.input / "anatomy").glob("*.jpg"))):
        pose_name = source_manifest["candidates"][index].get("pose", "freestyle_left")
        pose_angle = source_manifest["candidates"][index].get("pose_angle", 0.0)
        _, subject, interaction, joints = swimmer_controls(
            size, pose_name, angle_degrees=pose_angle, interaction_pad=0.065)
        joints_side = joints * (side / size)
        generated = cv2.imread(str(anatomy_path))
        person_mask = pose_guided_person_mask(generated, subject, interaction)
        cv2.imwrite(str(args.output / "masks" / f"candidate_{index:02d}.png"), person_mask)
        body = cv2.resize(generated, (side, side), interpolation=cv2.INTER_AREA)
        mask_side = cv2.resize(person_mask, (side, side), interpolation=cv2.INTER_AREA)
        body_mask = (mask_side > 96).astype(np.uint8) * 255
        opacity = pose_submersion_opacity(body_mask, joints_side)
        cv2.imwrite(str(args.output / "water_opacity" / f"candidate_{index:02d}.png"),
                    np.rint(opacity * 255).astype(np.uint8))
        layers = np.zeros(body_mask.shape, np.uint8)
        layers[(body_mask > 0) & (opacity < 0.30)] = 96
        layers[(body_mask > 0) & (opacity >= 0.30)] = 255
        cv2.imwrite(str(args.output / "water_layers" / f"candidate_{index:02d}.png"), layers)
        if args.preserve_generated_water:
            subject_side = cv2.resize(subject, (side, side), interpolation=cv2.INTER_NEAREST)
            interaction_side = cv2.resize(interaction, (side, side), interpolation=cv2.INTER_NEAREST)
            # Freeze the model's generated anatomy. The appearance-derived mask
            # protects those exact pixels while only the surrounding generated
            # water is colour-matched. Do not denoise, reshape, veil, or repaint
            # the body after inference.
            painted = match_generated_water(window, body, body_mask, interaction_side)
            alpha = water_adaptive_patch_alpha(interaction_side, window, swimmer_length)
        else:
            painted = window.copy()
            painted[body_mask > 0] = body[body_mask > 0]
            painted = clean_subject_texture(painted, body_mask)
            painted = pose_aware_submerge(window, painted, body_mask, joints_side)
            alpha = depth_aware_alpha(body_mask, opacity, swimmer_length)
        result = frame.copy()
        result[y0:y0 + side, x0:x0 + side] = np.clip(
            painted * alpha + window * (1 - alpha), 0, 255).astype(np.uint8)
        bx, by, bw, bh = cv2.boundingRect(body_mask)
        bbox = (x0 + bx, y0 + by, x0 + bx + bw, y0 + by + bh)
        rim_mask = cv2.dilate(body_mask, np.ones((7, 7), np.uint8))
        tint = patch_tint(window, painted, rim_mask, 5)
        seed = source_manifest["candidates"][index]["seed"]
        candidates.append((result, bbox, tint, seed))
        name = f"candidate_{index:02d}"
        cv2.imwrite(str(args.output / "images" / f"{name}.jpg"), result,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        preview = make_preview(result, bbox, f"silhouette composite {index} | seed {seed} | tint={tint:.1f}")
        cv2.imwrite(str(args.output / "previews" / f"{name}.jpg"), preview,
                    [cv2.IMWRITE_JPEG_QUALITY, 95])
        records.append({"candidate": index, "seed": seed, "pose": pose_name,
                        "pose_angle": pose_angle,
                        "patch_tint": round(tint, 2)})

    common_bbox = candidates[0][1]
    cv2.imwrite(str(args.output / "contact_sheet.jpg"), candidate_contact_sheet(candidates, common_bbox),
                [cv2.IMWRITE_JPEG_QUALITY, 95])
    (args.output / "manifest.json").write_text(json.dumps({
        "source_run": str(args.input),
        "method": ("immutable model-generated anatomy + water-adaptive surrounding-patch matte"
                   if args.preserve_generated_water else
                   "appearance-guided silhouette + pose-aware submersion"),
        "final_swimmer_length_px": swimmer_length, "candidates": records,
    }, indent=2))


if __name__ == "__main__":
    main()
