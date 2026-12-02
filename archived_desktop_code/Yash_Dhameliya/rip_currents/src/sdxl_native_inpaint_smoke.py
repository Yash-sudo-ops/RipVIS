"""Native SDXL inpainting of a swimmer into RipVIS water.

Unlike the earlier img2img route, this pipeline does not generate a separate
square scene and paste it into the frame.  SDXL receives the real RipVIS water
crop plus one broad, non-anatomical edit region, and jointly synthesizes the
swimmer, surface ripples, refraction, and wake in that context.

No ControlNet, OpenPose, pose image, skeleton, or person-shaped mask is used.

This module also holds the canvas, mask and caption helpers shared with
build_desktop277_pairs.py and train_real_inpaint_lora.py. Training canvases
are built with exactly these functions, so the LoRA sees the same window
geometry, drone-scale texture, edit-region shape and caption wording that it
receives here at generation time.
"""

import argparse
import json
import math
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
REFERENCE_POSE_TEXTS = (
    ("crawl_left", "Front crawl: left arm forward, right arm pulling, legs alternating."),
    ("crawl_right", "Front crawl: right arm forward, left arm pulling, legs alternating."),
    ("crawl_breathe_left", "Front crawl: head turned left, left elbow raised, right arm forward."),
    ("crawl_breathe_right", "Front crawl: head turned right, right elbow raised, left arm forward."),
    ("breaststroke_outsweep", "Breaststroke: both elbows bent, hands sweeping outward, frog kick."),
    ("breaststroke_glide", "Breaststroke: both arms extended ahead, legs together in a glide."),
    ("sidestroke_left", "Left sidestroke: one arm leading, the other pulling, legs scissoring."),
    ("sidestroke_right", "Right sidestroke: one arm leading, the other pulling, legs scissoring."),
    ("crawl_recovery", "Front crawl: one elbow recovering above water, opposite hand extended."),
    ("crawl_kick", "Front crawl: both arms reaching forward, legs flutter kicking underwater."),
)
ANATOMY_POSE_TEXTS = (
    ("front_crawl", "Prone front crawl, left arm reaching forward, right arm pulling beside the torso, flutter kick"),
    ("breaststroke", "Prone breaststroke, both arms bent and sweeping outward, two legs bent for a frog kick"),
    ("sidestroke", "Horizontal sidestroke, one arm reaching ahead, other arm beside the chest, scissor kick"),
    ("streamline", "Prone streamlined glide, both arms extended together ahead of the head, two straight legs trailing"),
    ("backstroke", "Horizontal backstroke, face upward, one arm reaching overhead, other arm beside the torso, flutter kick"),
)
ANATOMY_SCENE_PROMPT = (
    "Nadir drone photo, one adult swimmer in dark swimwear; "
    "connected head, torso, two arms and two legs. "
    "Head and shoulders above water; hips and legs visible beneath crossing ripples."
)
REFERENCE_RUN = Path(__file__).resolve().parents[1] / "dataset_sources" / "reference_masks_candidate09"
REFERENCE_PROMPT = (
    "Overhead drone photograph of one adult swimming. Connected natural head, torso, "
    "two arms and two legs. Head and shoulders above water; a wave crosses the waist. "
    "Hips and legs visible underwater through translucent ripples, refracted and lower contrast. "
    "Sharp realistic skin and dark swimwear."
)
REFERENCE_SCENE_PROMPT = (
    "Overhead drone photo of one adult swimming horizontally in dark swimwear. Complete natural "
    "head, torso, two arms and two legs. Head and shoulders above water; a wave "
    "crosses the waist. Hips and legs visible underwater through clear ripples. "
    "Sharp realistic skin and water."
)
DIVERSE_SCENE_PROMPT = (
    "top-down drone photograph of one adult at the ocean surface; one head, two arms, and two legs; "
    "natural connected anatomy; upper chest above water; waist, hips and legs visible below translucent water; "
    "ocean water crossing the hips; photorealistic"
)
EXACT_DIVERSE_POSE_TEXTS = (
    # This is intentionally a pose *set*, not seed-only variation.  Each text
    # describes a distinct real swimming action represented in the curated
    # training material; the broad mask and water pass remain unchanged.
    ("front_crawl_breathing", "front crawl, head turned sideways to breathe, one elbow raised above water"),
    ("front_crawl_recovery", "front crawl recovery, one straight arm reaching forward and the other arm trailing underwater"),
    ("breaststroke_glide", "breaststroke glide, face at the surface, both arms forward and two legs together underwater"),
    ("breaststroke_kick", "breaststroke kick, face at the surface, arms close to the torso and bent frog-kick legs underwater"),
    ("sidestroke_scissor", "sidestroke, side-facing head, staggered arms and a clear scissor kick below water"),
    ("backstroke", "backstroke, face upward above water, one arm recovering and two straight kicking legs underwater"),
    ("back_float", "relaxed back float, face upward, arms slightly apart and legs below translucent water"),
    ("freestyle_streamline", "freestyle streamline, face-down head at surface, both arms forward and connected legs below water"),
)
REFERENCE_GEOMETRY_POSES = (
    ("crawl_left_recovery", "Adult swimming front crawl, left arm forward, right arm pulling"),
    ("crawl_right_recovery", "Adult swimming front crawl, right arm forward, left arm pulling"),
    ("crawl_breath_left", "Prone front crawl, head turned left to breathe, arms alternating"),
    ("crawl_breath_right", "Prone front crawl, head turned right to breathe, arms alternating"),
    ("breaststroke_outsweep", "Prone breaststroke, both elbows bent and hands sweeping outward"),
    ("breaststroke_glide", "Prone breaststroke glide, arms extended ahead, legs together"),
    ("sidestroke_scissor", "Horizontal sidestroke, one arm leading, legs in a scissor kick"),
    ("butterfly_recovery", "Prone butterfly stroke, both arms low beside the water"),
)
REFERENCE_GEOMETRY_SCENE = (
    "Overhead drone photograph of one complete adult swimmer wearing plain swimwear. "
    "Natural human body in a horizontal swimming pose. Head and upper back break "
    "the surface. A small wave passes over the waist and hips; both legs continue "
    "under clear green water, visible through ripples at lower contrast. "
    "Realistic connected arms and legs."
)
PROMPT_PREFIX = (
    "photorealistic nadir drone photo; one complete adult swimmer intersecting the ocean surface; "
    "natural connected anatomy; visible wave crosses in front of waist; head and shoulders above water; "
    "hips and legs visible beneath translucent waves; refracted low-contrast underwater limbs"
)
NEGATIVE = (
    "pasted, floating above water, entire body above water, fully dry body, dry legs, water behind the whole body, "
    "cropped body, missing limbs, extra limbs, fused limbs, "
    "disconnected limbs, malformed anatomy, duplicate person, CGI, illustration, blur, noise"
)
SURFACE_REFINE_PROMPT = (
    "same swimmer, same pose and connected anatomy; head, shoulders and upper back clearly above water; "
    "a visible wave crest crosses in front of the waist; translucent moving ocean water overlaps the hips and legs; "
    "both complete legs remain visible underwater with refraction and lower contrast; photorealistic surface ripples"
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


# --------------------------------------------------------------------------
# Shared training/inference helpers (imported by build_desktop277_pairs.py)
# --------------------------------------------------------------------------
GEN_SIZE = 1024
OCCUPANCY = Config().occupancy           # swimmer length / window side (0.42)
DRONE_LENGTH_RANGE = (75.0, 100.0)       # final swimmer length in RipVIS pixels
CLIP_TOKEN_LIMIT = 77


def broad_edit_region(size: int, rng: np.random.Generator,
                      angle_deg: float | None = None,
                      center: tuple[int, int] | None = None) -> tuple[np.ndarray, dict]:
    """Broad, non-anatomical edit region: body-axis ellipse plus a wake tail.

    The ellipse's long axis is the body axis and the wake tail sits on the
    +axis side, i.e. toward the feet. Training passes the real swimmer's
    head->feet angle; generation draws a random one. The model therefore learns
    "legs go toward the tail", which is also the side surface_crossing_mask()
    covers with water.

    The tail must protrude beyond the main ellipse. The previous offset
    (0.08-0.14) and length (0.16-0.21) left it inside the ellipse almost
    always, so the mask was symmetric and gave no leg-side cue at all.
    """
    mask = np.zeros((size, size), np.uint8)
    if center is None:
        center = (round(size * rng.uniform(0.48, 0.52)),
                  round(size * rng.uniform(0.48, 0.52)))
    if angle_deg is None:
        angle_deg = float(rng.uniform(-180.0, 180.0))
    long_axis = float(rng.uniform(0.31, 0.37))
    short_axis = float(rng.uniform(0.20, 0.25))
    axes = (round(size * long_axis), round(size * short_axis))
    cv2.ellipse(mask, (int(center[0]), int(center[1])), axes, angle_deg, 0, 360, 255, -1)
    wake_offset = size * float(rng.uniform(0.22, 0.27))
    radians = math.radians(angle_deg)
    wake_center = (round(center[0] + wake_offset * math.cos(radians)),
                   round(center[1] + wake_offset * math.sin(radians)))
    cv2.ellipse(mask, wake_center,
                (round(size * rng.uniform(0.16, 0.19)), round(size * rng.uniform(0.10, 0.14))),
                angle_deg, 0, 360, 255, -1)
    return mask, {"center": [int(center[0]), int(center[1])],
                  "angle_deg": round(float(angle_deg), 2), "axes": list(axes)}


def water_only(frame: np.ndarray, person_boxes) -> np.ndarray:
    """The photo with every person box (plus 15%) filled from surrounding water.

    Used only to build padding: reflecting this image extends the water
    outward without mirroring arms or legs. Inpainting runs at <=512 px for
    speed; the original pixels outside the boxes are kept exactly.
    """
    height, width = frame.shape[:2]
    hole = np.zeros((height, width), np.uint8)
    for box in person_boxes:
        x0, y0, x1, y1 = (float(v) for v in box)
        mx, my = 0.15 * (x1 - x0), 0.15 * (y1 - y0)
        cv2.rectangle(hole, (int(max(0, x0 - mx)), int(max(0, y0 - my))),
                      (int(min(width - 1, x1 + mx)), int(min(height - 1, y1 + my))), 255, -1)
    if not hole.any():
        return frame
    scale = min(1.0, 512 / max(height, width))
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    small = cv2.resize(frame, size, interpolation=cv2.INTER_AREA) if scale < 1 else frame
    small_hole = cv2.resize(hole, size, interpolation=cv2.INTER_NEAREST) if scale < 1 else hole
    filled = cv2.inpaint(small, small_hole, 5, cv2.INPAINT_TELEA)
    if scale < 1:
        filled = cv2.resize(filled, (width, height), interpolation=cv2.INTER_CUBIC)
    result = frame.copy()
    result[hole > 0] = filled[hole > 0]
    return result


def drone_scale_canvas(frame: np.ndarray, center_xy, length_px: float,
                       final_length: float | None = None,
                       jpeg_quality: int | None = None,
                       pad_person_boxes=None, max_pad_fraction: float = 0.75):
    """Square window with the swimmer at OCCUPANCY of its side, resized to GEN_SIZE.

    Without ``final_length`` this is exactly the RipVIS path used in main().
    With it (training), the window is first reduced to the size it would have
    if the swimmer were ``final_length`` drone pixels long and optionally JPEG
    re-encoded, so the 1024 px canvas has the same soft, upscaled texture as a
    RipVIS window.

    By default a window that does not fit returns None. With
    ``pad_person_boxes`` (training on close-ups) the window stays centred and
    the missing area is filled by reflecting water_only(), unless more than
    ``max_pad_fraction`` of the window would be padding.
    Returns (canvas, (x0, y0, side), center_in_canvas, pad_fraction) or None;
    x0/y0 are in original photo coordinates and may be negative when padded.
    """
    height, width = frame.shape[:2]
    side = round(length_px / OCCUPANCY)
    if side < 8:
        return None
    pad_fraction = 0.0
    if pad_person_boxes is None:
        if side > min(height, width):
            return None
        x0 = int(np.clip(round(center_xy[0] - side / 2), 0, width - side))
        y0 = int(np.clip(round(center_xy[1] - side / 2), 0, height - side))
        window = frame[y0:y0 + side, x0:x0 + side]
    else:
        x0 = int(round(center_xy[0] - side / 2))
        y0 = int(round(center_xy[1] - side / 2))
        inside_w = min(width, x0 + side) - max(0, x0)
        inside_h = min(height, y0 + side) - max(0, y0)
        if inside_w <= 0 or inside_h <= 0:
            return None
        pad_fraction = 1.0 - inside_w * inside_h / side ** 2
        if pad_fraction > max_pad_fraction:
            return None
        # Work at <=2048 px: the window is reduced to drone size afterwards anyway.
        work = min(1.0, 2048 / side)
        source = frame if work == 1.0 else cv2.resize(
            frame, (max(1, round(width * work)), max(1, round(height * work))),
            interpolation=cv2.INTER_AREA)
        sh, sw = source.shape[:2]
        wx0, wy0, wside = round(x0 * work), round(y0 * work), max(1, round(side * work))
        left, top = max(0, -wx0), max(0, -wy0)
        right, bottom = max(0, wx0 + wside - sw), max(0, wy0 + wside - sh)
        if left or top or right or bottom:
            water = water_only(source, [[v * work for v in box] for box in pad_person_boxes])
            padded = cv2.copyMakeBorder(water, top, bottom, left, right, cv2.BORDER_REFLECT_101)
            padded[top:top + sh, left:left + sw] = source      # real pixels stay real
            window = padded[wy0 + top:wy0 + top + wside, wx0 + left:wx0 + left + wside]
        else:
            window = source[wy0:wy0 + wside, wx0:wx0 + wside]
    if final_length is not None:
        drone_side = max(8, round(final_length / OCCUPANCY))
        if drone_side < side:
            window = cv2.resize(window, (drone_side, drone_side), interpolation=cv2.INTER_AREA)
        if jpeg_quality is not None:
            ok, buffer = cv2.imencode(".jpg", window, [cv2.IMWRITE_JPEG_QUALITY, int(jpeg_quality)])
            if ok:
                window = cv2.imdecode(buffer, cv2.IMREAD_COLOR)
    canvas = cv2.resize(window, (GEN_SIZE, GEN_SIZE), interpolation=cv2.INTER_CUBIC)
    scale = GEN_SIZE / side
    center_in_canvas = ((center_xy[0] - x0) * scale, (center_xy[1] - y0) * scale)
    return canvas, (x0, y0, side), center_in_canvas, pad_fraction


def body_axis(kp_xy: np.ndarray, kp_conf: np.ndarray, box, min_conf: float = 0.3):
    """Head->feet direction from COCO keypoints, plus body centre and length.

    Uses the lowest visible body point (ankles, knees, hips, else shoulders),
    so partially submerged swimmers with hidden legs still get a direction.
    Length is the box's extent along that axis (exact for a thin body).
    Returns (center, angle_deg, length, source) or None.
    """
    def middle(indices):
        points = [kp_xy[i] for i in indices if kp_conf[i] >= min_conf and np.any(kp_xy[i] > 0)]
        return np.mean(points, axis=0) if points else None

    head, shoulders = middle(range(5)), middle((5, 6))
    lower_points = (("ankles", middle((15, 16))), ("knees", middle((13, 14))),
                    ("hips", middle((11, 12))))
    top = head if head is not None else shoulders
    source, lower = next(((name, point) for name, point in lower_points if point is not None),
                         (None, None))
    if lower is None and head is not None and shoulders is not None:
        source, lower = "shoulders", shoulders
    if top is None or lower is None:
        return None
    vector = lower - top
    if np.linalg.norm(vector) < 4:
        return None
    angle = math.degrees(math.atan2(float(vector[1]), float(vector[0])))
    x0, y0, x1, y1 = (float(v) for v in box)
    radians = math.radians(angle)
    length = abs((x1 - x0) * math.cos(radians)) + abs((y1 - y0) * math.sin(radians))
    length = min(length, math.hypot(x1 - x0, y1 - y0))
    center = np.array([(x0 + x1) / 2, (y0 + y1) / 2])
    return center, angle, length, f"head_to_{source}"


def life_jacket_fraction(image: np.ndarray, box) -> float:
    """Share of vivid orange/red/yellow pixels in the person box (review it, don't trust blindly)."""
    height, width = image.shape[:2]
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(width, x1), min(height, y1)
    if x1 <= x0 or y1 <= y0:
        return 0.0
    hsv = cv2.cvtColor(image[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    hue, saturation, value = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    vivid = ((hue <= 35) | (hue >= 170)) & (saturation >= 140) & (value >= 110)
    return float(vivid.mean())


SUBMERSION_PHRASES = {
    "partial": "head and shoulders above water, lower body submerged",
    "surface_float": "floating at the surface",
    "underwater": "swimming just below the surface",
}
CROSSING_OVER = {"water_visibly_over_body", "water_visibly_over_upper_back",
                 "water_over_trailing_body", "yes_torso_and_hips"}
ATTIRE_LIFE_JACKET = "wearing a life jacket"
ATTIRE_SWIMWEAR = "in swimwear"


def caption(view: str, attire: str, submersion: str | None, crossing: str | None) -> str:
    """One template for training captions and generation prompts (well under 77 CLIP tokens)."""
    parts = [f"{view} of one adult swimmer", attire,
             SUBMERSION_PHRASES.get(submersion or "", "in the water")]
    if crossing in CROSSING_OVER:
        parts.append("water crossing the body")
    elif crossing and crossing.startswith("visible_waterline"):
        parts.append("a visible waterline at the body")
    elif crossing == "waterline_at_lower_legs":
        parts.append("waterline at the lower legs")
    return ", ".join(parts)


def warn_if_truncated(pipe, text: str, label: str) -> None:
    """CLIP silently drops everything after 77 tokens; say so instead."""
    tokens = len(pipe.tokenizer(text).input_ids)
    if tokens > CLIP_TOKEN_LIMIT:
        print(f"[warning] {label} has {tokens} CLIP tokens; text after {CLIP_TOKEN_LIMIT} "
              f"is ignored: {text!r}", flush=True)


def feathered_edit_alpha(mask: np.ndarray, output_size: int) -> np.ndarray:
    resized = cv2.resize(mask, (output_size, output_size), interpolation=cv2.INTER_AREA)
    sigma = max(2.0, output_size * 0.045)
    return cv2.GaussianBlur(resized.astype(np.float32) / 255.0, (0, 0), sigma)[..., None]


def mild_interaction_sharpen(image: np.ndarray, edit_region: np.ndarray,
                             amount: float) -> np.ndarray:
    """Apply restrained unsharp masking inside the broad generated region.

    This improves the readability of already-correct limbs at drone scale. It
    deliberately uses the same non-anatomical interaction mask as inpainting,
    so it neither supplies nor modifies a human silhouette. A soft, eroded
    blend avoids sharpening the inpaint boundary or creating a rectangular
    halo in the surrounding RipVIS water.
    """
    if amount <= 0:
        return image
    blurred = cv2.GaussianBlur(image, (0, 0), 1.15)
    sharpened = cv2.addWeighted(image, 1.0 + amount, blurred, -amount, 0)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17))
    interior = cv2.erode(edit_region, kernel)
    alpha = cv2.GaussianBlur(interior.astype(np.float32) / 255.0,
                             (0, 0), 7.0)[..., None]
    return np.clip(sharpened.astype(np.float32) * alpha
                   + image.astype(np.float32) * (1.0 - alpha), 0, 255).astype(np.uint8)


def surface_crossing_mask(edit_region: np.ndarray, record: dict,
                          rng: np.random.Generator) -> np.ndarray:
    """Expose the water-facing half of the interaction area for refinement.

    The first pass owns the swimmer anatomy. This second-pass mask begins at an
    irregular waist-like wave front and extends through the likely trailing
    water/leg side. It gives inpainting enough room to render water *over* the
    lower body instead of merely tinting a thin stripe. It is still a broad
    water region, never a silhouette or skeleton.
    """
    height, width = edit_region.shape
    yy, xx = np.indices((height, width), dtype=np.float32)
    cx, cy = map(float, record["center"])
    angle = np.deg2rad(float(record["angle_deg"]))
    long_radius, short_radius = map(float, record["axes"])
    dx, dy = xx - cx, yy - cy
    along = dx * np.cos(angle) + dy * np.sin(angle)
    across = -dx * np.sin(angle) + dy * np.cos(angle)

    # A wave front perpendicular to the likely long body direction. The wake
    # lobe in broad_edit_region is placed on +along, so that side is the best
    # available non-anatomical estimate of the hips/legs and trailing water.
    location = float(rng.uniform(-0.02, 0.12) * long_radius)
    phase = float(rng.uniform(0, 2 * np.pi))
    waviness = (0.045 * long_radius * np.sin(across / max(8.0, short_radius) * 8.0 + phase)
                 + 0.022 * long_radius * np.sin(across / max(8.0, short_radius) * 17.0 - phase))
    front = location + waviness
    water_side = along >= front
    # Keep surrounding water beside the legs so the model can produce
    # refraction, ripples and wake instead of another opaque body overlay.
    water_side &= np.abs(across) <= short_radius * 0.92
    water_side &= edit_region > 0
    mask = water_side.astype(np.uint8) * 255
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)


def generated_head_protection(image: np.ndarray, detector) -> tuple[np.ndarray, dict]:
    """Read the already-generated person for face protection and water placement.

    This does not condition SDXL or change the first-pass generated anatomy.
    An uncertain detection returns an empty mask, allowing the caller to keep
    the first-pass output instead of risking a damaged face.
    """
    result = detector.predict(image, device="cpu", imgsz=640, conf=0.05,
                              verbose=False)[0]
    protection = np.zeros(image.shape[:2], np.uint8)
    if result.boxes is None or len(result.boxes) == 0 or result.keypoints is None:
        return protection, {"detected": False}
    best = int(result.boxes.conf.argmax())
    confidence = float(result.boxes.conf[best])
    if confidence < 0.5:
        return protection, {"detected": False, "confidence": round(confidence, 3)}
    all_xy = result.keypoints.xy[best].cpu().numpy()
    all_scores = result.keypoints.conf[best].cpu().numpy()
    xy, scores = all_xy[:5], all_scores[:5]
    valid = (scores > 0.18) & np.any(xy > 0, axis=1)
    if int(valid.sum()) < 2:
        return protection, {"detected": False, "confidence": round(confidence, 3)}
    points = xy[valid]
    center = np.mean(points, axis=0)
    span = np.ptp(points, axis=0)
    axes = np.maximum(30, np.round(span * 0.8 + 22)).astype(int)
    cv2.ellipse(protection, tuple(np.round(center).astype(int)), tuple(axes),
                0, 0, 360, 255, -1)
    record = {"detected": True, "confidence": round(confidence, 3),
              "center": np.round(center).astype(int).tolist(),
              "axes": axes.tolist(),
              "complete_arms": bool(np.all(all_scores[5:11] >= 0.45)),
              "complete_legs": bool(np.all(all_scores[11:17] >= 0.45))}
    if record["complete_legs"]:
        record["leg_joints"] = np.round(all_xy[11:17]).astype(int).tolist()
    for name, indices in (("shoulders", (5, 6)), ("hips", (11, 12)),
                          ("knees", (13, 14)), ("ankles", (15, 16))):
        if all(float(all_scores[j]) >= 0.45 for j in indices):
            record[name] = np.mean(all_xy[list(indices)], axis=0).round().astype(int).tolist()
    return protection, record


def anatomy_anchored_water_mask(edit_region: np.ndarray, landmarks: dict,
                                rng: np.random.Generator) -> np.ndarray | None:
    """Broad lower-body water canvas, oriented from generated shoulders to feet.

    The landmarks are read *after* SDXL made the person. They are never passed
    into the generative model, and the mask is a wide water half-plane rather
    than a person-shaped cutout. If the detector cannot establish a plausible
    shoulder/hip/ankle ordering, the caller keeps the first-pass image.
    """
    if not all(name in landmarks for name in ("shoulders", "hips", "knees", "ankles")):
        return None
    shoulder = np.asarray(landmarks["shoulders"], dtype=np.float32)
    hip = np.asarray(landmarks["hips"], dtype=np.float32)
    knee = np.asarray(landmarks["knees"], dtype=np.float32)
    ankle = np.asarray(landmarks["ankles"], dtype=np.float32)
    torso = hip - shoulder
    leg = ankle - hip
    body_length = float(np.linalg.norm(ankle - shoulder))
    if not 90 <= body_length <= edit_region.shape[0] * 0.85:
        return None
    if np.linalg.norm(torso) < 25 or np.linalg.norm(leg) < 35:
        return None
    axis = (ankle - shoulder) / body_length
    if np.dot(torso, axis) < 0.35 * np.linalg.norm(torso):
        return None
    if np.dot(knee - hip, axis) < 0.2 * np.linalg.norm(knee - hip):
        return None
    # The irregular waterline crosses the hips; the head, shoulders and most
    # of the torso stay outside the second-pass edit even if the swimmer turns.
    front = hip + 0.04 * torso
    yy, xx = np.indices(edit_region.shape, dtype=np.float32)
    dx, dy = xx - front[0], yy - front[1]
    along = dx * axis[0] + dy * axis[1]
    across = -dx * axis[1] + dy * axis[0]
    phase = float(rng.uniform(0, 2 * np.pi))
    waviness = (0.045 * body_length * np.sin(across / max(12.0, body_length * 0.15) + phase)
                 + 0.018 * body_length * np.sin(across / max(7.0, body_length * 0.06) - phase))
    mask = ((along >= waviness) & (edit_region > 0)).astype(np.uint8) * 255
    if np.count_nonzero(mask) < 0.06 * np.count_nonzero(edit_region):
        return None
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lora-path", type=Path, required=True)
    parser.add_argument("--lora-scale", type=float, default=1.0,
                        help="1.0 applies the LoRA at the strength it was trained with "
                             "(lora_alpha = rank); the old 0.2 left mostly base SDXL")
    parser.add_argument("--view", default="photo",
                        help="view label from the training captions (see build_desktop277_pairs.py --viewpoints)")
    parser.add_argument("--guidance-scale", type=float, default=7.0)
    parser.add_argument("--candidates", type=int, default=3)
    parser.add_argument("--frame-stride", type=int, default=1,
                        help="advance through held-out RipVIS frames; 5 selects distinct source videos in the 40-frame test set")
    parser.add_argument("--frame-name", type=str, default=None,
                        help="optional single RipVIS frame for controlled prompt comparisons")
    parser.add_argument("--all-ripvis-videos", action="store_true",
                        help="use held-out frames from all RipVIS videos with reference masks")
    parser.add_argument("--reference-fixed-spot", action="store_true",
                        help="use the approved candidate09 water placement for controlled comparisons")
    parser.add_argument("--seed", type=int, default=12007)
    parser.add_argument("--steps", type=int, default=40)
    parser.add_argument("--swimmer-length", type=int, default=90)
    parser.add_argument("--strength", type=float, default=0.99)
    parser.add_argument("--surface-refine-strength", type=float, default=0.38)
    parser.add_argument("--reference-water-rise", type=float, default=0.0,
                        help="candidate09 profile: optional experimental water-mask rise; 0 reproduces the approved final mask")
    parser.add_argument("--anatomy-sharpen", type=float, default=0.0,
                        help="mild unsharp amount inside the broad generated region; 0 disables it")
    parser.add_argument("--surface-refine", action=argparse.BooleanOptionalAction,
                        default=False,
                        help="optional second inpaint pass; disabled by default to preserve anatomy")
    parser.add_argument("--testing-profile", choices=("default", "candidate09", "candidate09_exact", "candidate09_exact_diverse", "reference_geometry_generalization"), default="default",
                        help="reference_geometry_generalization transfers the approved broad edit mask to different RipVIS videos with genuinely varied pose prompts")
    parser.add_argument("--life-jacket", action=argparse.BooleanOptionalAction,
                        default=False,
                        help="allow and explicitly request the life jackets present in the real training set")
    parser.add_argument("--pose-variant-prompts", action="store_true",
                        help="pass each candidate's pose description to SDXL instead of only changing its label")
    parser.add_argument("--anatomy-prompt-bank", action="store_true",
                        help="use five concise, distinct swimming poses with explicit connected anatomy")
    parser.add_argument("--seed-stride", type=int, default=0,
                        help="increment seed between candidates; 0 retains the reference seed")
    parser.add_argument("--protect-generated-face", action="store_true",
                        help="read the generated face for water-pass protection; with anatomy-aware masking, also read body orientation")
    parser.add_argument("--anatomy-aware-water-mask", action="store_true",
                        help="align the broad second-pass water mask to generated shoulders, hips and legs; requires face protection")
    parser.add_argument("--pose-offset", type=int, default=0,
                        help="start at this pose-bank index for a focused test")
    parser.add_argument("--face-detector", type=Path, default=Path("models/yolo11m-pose.pt"))
    args = parser.parse_args()
    if args.frame_stride < 1:
        parser.error("--frame-stride must be at least 1")
    if args.anatomy_aware_water_mask and not (args.surface_refine and args.protect_generated_face):
        parser.error("--anatomy-aware-water-mask requires --surface-refine and --protect-generated-face")
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    if not (args.lora_path / "pytorch_lora_weights.safetensors").exists():
        raise FileNotFoundError(f"trained LoRA not found in {args.lora_path}")
    for name in ("images", "previews", "native_inpaint_outputs", "surface_refine_outputs",
                 "sharpness_outputs",
                 "surface_refine_masks", "face_protection_masks", "edit_regions", "source_windows"):
        (args.output / name).mkdir(parents=True, exist_ok=True)

    cfg = Config()
    frame_paths = sorted(path for path in cfg.test_frames_dir.glob("*")
                         if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png"})
    is_reference_profile = args.testing_profile in {"candidate09", "candidate09_exact", "candidate09_exact_diverse", "reference_geometry_generalization"}
    if args.testing_profile in {"candidate09", "candidate09_exact", "candidate09_exact_diverse"} and not args.all_ripvis_videos:
        frame_paths = [path for path in frame_paths if path.name.startswith("video_19_")]
    if args.testing_profile == "candidate09_exact_diverse":
        # Use the same source frame as the user's approved exact-geometry
        # example.  This isolates pose conditioning from changing water input.
        frame_paths = [path for path in frame_paths if path.name.endswith("frame_0048.jpg")]
    if args.frame_name:
        frame_paths = [path for path in frame_paths if path.name == args.frame_name]
    if not frame_paths:
        raise FileNotFoundError(f"no RipVIS frames in {cfg.test_frames_dir}")
    rng = np.random.default_rng(args.seed)
    generation_size = GEN_SIZE
    pipe = load_pipe(args.lora_path, args.lora_scale)
    detector = None
    if args.protect_generated_face:
        if not args.face_detector.is_file():
            raise FileNotFoundError(args.face_detector)
        from ultralytics import YOLO
        detector = YOLO(str(args.face_detector))

    candidates, records = [], []
    for index in range(args.candidates):
        frame_path = frame_paths[(index * args.frame_stride) % len(frame_paths)]
        frame = cv2.imread(str(frame_path))
        candidate_length = (81 if is_reference_profile
                            else round(args.swimmer_length * (0.90 + 0.025 * (index % 9))))
        # Placement remains background-aware even in the reference profile:
        # the approved posture/masks must not be dropped into breaking foam.
        if args.testing_profile in {"candidate09_exact", "candidate09_exact_diverse"} or args.reference_fixed_spot:
            # The user-approved exact-geometry sample used this clean water
            # position.  Keep it fixed so only pose/seed vary in the batch.
            spot = (1004, 743)
        else:
            spot = find_water_spot(frame, candidate_length, rng, cfg.edge_margin)
            if spot is None:
                raise RuntimeError(f"no calm-water placement in {frame_path}")
        cx, cy = spot
        # Same window geometry and cubic upscale that build_desktop277_pairs.py
        # applies to the training photos (drone_scale_canvas without the
        # extra drone-resolution step, because RipVIS already is drone scale).
        built = drone_scale_canvas(frame, (cx, cy), candidate_length)
        if built is None:
            raise RuntimeError(f"swimmer window does not fit in {frame_path}")
        source, (x0, y0, side), _, _ = built
        real_window = frame[y0:y0 + side, x0:x0 + side]
        if is_reference_profile:
            edit_region = cv2.imread(
                str(REFERENCE_RUN / "edit_regions" / "candidate_09.png"), cv2.IMREAD_GRAYSCALE)
            if edit_region is None:
                raise FileNotFoundError("approved candidate 09 edit mask is unavailable")
            mask_record = {"center": [504, 506], "angle_deg": -14.8, "axes": [355, 219]}
        else:
            edit_region, mask_record = broad_edit_region(generation_size, rng)
        cv2.imwrite(str(args.output / "edit_regions" / f"candidate_{index:02d}.png"), edit_region)
        cv2.imwrite(str(args.output / "source_windows" / f"candidate_{index:02d}.jpg"), source,
                    [cv2.IMWRITE_JPEG_QUALITY, 96])
        seed = (args.seed + index * args.seed_stride if args.pose_variant_prompts
                else args.seed if args.testing_profile == "candidate09_exact_diverse"
                else args.seed if args.testing_profile == "candidate09"
                else args.seed if args.testing_profile == "candidate09_exact"
                else args.seed + index * 10007)
        pose_bank = (ANATOMY_POSE_TEXTS if args.anatomy_prompt_bank
                     else REFERENCE_GEOMETRY_POSES if args.testing_profile == "reference_geometry_generalization"
                     else EXACT_DIVERSE_POSE_TEXTS if args.testing_profile == "candidate09_exact_diverse"
                     else REFERENCE_POSE_TEXTS if args.testing_profile in {"candidate09", "candidate09_exact"}
                     else POSE_TEXTS)
        pose_name, pose_text = pose_bank[(index + args.pose_offset) % len(pose_bank)]
        # Put the pose and above/below-water relationship first so CLIP never
        # truncates the conditioning that matters most for this task.
        # The default profile uses the exact caption template the LoRA was
        # trained on. Stroke names are not in the training captions, so they are
        # only prepended on request (--pose-variant-prompts). Avoid "without a
        # life jacket": CLIP does not understand negation, so it adds the concept.
        attire = ATTIRE_LIFE_JACKET if args.life_jacket else ATTIRE_SWIMWEAR
        trained_caption = caption(args.view, attire, "partial", "water_visibly_over_body")
        prompt = (f"{pose_text}. {ANATOMY_SCENE_PROMPT}" if args.anatomy_prompt_bank
                  else f"{pose_text}. {REFERENCE_GEOMETRY_SCENE}" if args.testing_profile == "reference_geometry_generalization"
                  else f"{pose_text}. {REFERENCE_SCENE_PROMPT}" if args.pose_variant_prompts and is_reference_profile
                  else f"{pose_text}. {DIVERSE_SCENE_PROMPT}" if args.testing_profile == "candidate09_exact_diverse"
                  else REFERENCE_PROMPT if args.testing_profile in {"candidate09", "candidate09_exact"}
                  else f"{pose_text}, {trained_caption}" if args.pose_variant_prompts
                  else trained_caption)
        warn_if_truncated(pipe, prompt, f"candidate {index} prompt")
        # Reference-profile captions already specify dark swimwear. Mentioning
        # "life jacket" in either conditioning stream can pull in bright
        # flotation artifacts, even when it appears in a negative prompt.
        negative_prompt = (NEGATIVE if is_reference_profile or args.life_jacket
                           else f"{NEGATIVE}, life jacket")
        if not is_reference_profile and not args.pose_variant_prompts:
            pose_name = "trained_caption"   # no stroke text reached SDXL
        # One fixed LoRA strength for every candidate. The old per-candidate
        # jitter (0.10-0.30) mixed LoRA strength into the comparison.
        candidate_lora_scale = args.lora_scale
        pipe.set_adapters(["swimmer"], [candidate_lora_scale])
        generated_pil = pipe(
            prompt=prompt,
            negative_prompt=negative_prompt,
            image=Image.fromarray(cv2.cvtColor(source, cv2.COLOR_BGR2RGB)),
            mask_image=Image.fromarray(edit_region),
            strength=args.strength,
            guidance_scale=args.guidance_scale,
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
        face_record = {"detected": False}
        if args.surface_refine:
            face_protection = np.zeros_like(edit_region)
            if detector is not None:
                face_protection, face_record = generated_head_protection(generated, detector)
                cv2.imwrite(str(args.output / "face_protection_masks" /
                                f"candidate_{index:02d}.png"), face_protection)
            if args.anatomy_aware_water_mask:
                surface_mask = anatomy_anchored_water_mask(
                    edit_region, face_record, np.random.default_rng(seed + 300007))
                face_record["water_mask_aligned"] = surface_mask is not None
                face_record["water_mask_source"] = "detected_hips_and_legs"
                if surface_mask is None:
                    # YOLO rarely finds every leg joint on a small, partly
                    # submerged swimmer. Previously this left the mask empty,
                    # so the water pass silently did nothing. The edit region's
                    # tail marks the leg side by training design, so use it.
                    surface_mask = surface_crossing_mask(
                        edit_region, mask_record, np.random.default_rng(seed + 300007))
                    face_record["water_mask_source"] = "edit_region_tail"
            elif is_reference_profile:
                surface_mask = cv2.imread(
                    str(REFERENCE_RUN / "surface_refine_masks" / "candidate_09.png"),
                    cv2.IMREAD_GRAYSCALE)
                if surface_mask is None:
                    raise FileNotFoundError("approved candidate 09 surface mask is unavailable")
                # Extend only the leading water edge toward the swimmer's hips.
                # Unioning with the shifted mask keeps all trailing-water room
                # instead of translating/cropping the complete interaction area.
                rise_px = float(args.reference_water_rise * mask_record["axes"][0])
                angle = np.deg2rad(float(mask_record["angle_deg"]))
                shift_x = -rise_px * np.cos(angle)
                shift_y = -rise_px * np.sin(angle)
                shifted = cv2.warpAffine(
                    surface_mask,
                    np.float32([[1, 0, shift_x], [0, 1, shift_y]]),
                    (surface_mask.shape[1], surface_mask.shape[0]),
                    flags=cv2.INTER_NEAREST,
                    borderMode=cv2.BORDER_CONSTANT,
                    borderValue=0,
                )
                surface_mask = cv2.bitwise_or(surface_mask, shifted)
            else:
                surface_mask = surface_crossing_mask(
                    edit_region, mask_record, np.random.default_rng(seed + 300007))
            if detector is not None:
                surface_mask[face_protection > 0] = 0
            cv2.imwrite(str(args.output / "surface_refine_masks" / f"candidate_{index:02d}.png"),
                        surface_mask)
            if not np.any(surface_mask):
                refined = generated.copy()
                face_record["water_pass"] = "skipped_empty_mask"
            else:
                refined_pil = pipe(
                    prompt=SURFACE_REFINE_PROMPT,
                    negative_prompt=negative_prompt,
                    image=generated_pil,
                    mask_image=Image.fromarray(surface_mask),
                    strength=args.surface_refine_strength,
                    guidance_scale=6.5,
                    num_inference_steps=args.steps,
                    generator=torch.Generator("cpu").manual_seed(seed + 500003),
                ).images[0]
                refined = cv2.cvtColor(np.asarray(refined_pil), cv2.COLOR_RGB2BGR)
                # An undetected face no longer cancels the pass: the water mask
                # only covers the leg side, and the blend below keeps every
                # first-pass pixel outside it.
                if args.anatomy_aware_water_mask:
                    # Preserve every generated body pixel outside the broad
                    # underwater edit, not just the face. This avoids VAE
                    # drift in the head, arms and above-water torso.
                    alpha = cv2.GaussianBlur(surface_mask.astype(np.float32) / 255.0,
                                             (0, 0), 4.0)[..., None]
                    refined = np.clip(refined.astype(np.float32) * alpha
                                      + generated.astype(np.float32) * (1 - alpha),
                                      0, 255).astype(np.uint8)
                elif detector is not None:
                    # The VAE can change pixels outside the binary inpaint mask.
                    # Preserve the face from this same generated first pass.
                    alpha = cv2.GaussianBlur(
                        face_protection.astype(np.float32) / 255.0,
                        (0, 0), 5.0)[..., None]
                    refined = np.clip(generated.astype(np.float32) * alpha
                                      + refined.astype(np.float32) * (1 - alpha),
                                      0, 255).astype(np.uint8)
                if detector is not None and args.anatomy_aware_water_mask and face_record.get("complete_legs"):
                    _, refined_record = generated_head_protection(refined, detector)
                    # Legs no longer detectable after the pass means water now
                    # covers them, which is the goal. The old check reverted
                    # exactly those successes. Only legs that are still clearly
                    # visible but were redrawn somewhere else are rejected.
                    if refined_record.get("complete_legs"):
                        before_joints = np.asarray(face_record["leg_joints"], dtype=np.float32)
                        after_joints = np.asarray(refined_record["leg_joints"], dtype=np.float32)
                        joint_shift = float(np.median(np.linalg.norm(after_joints - before_joints, axis=1)))
                        face_record["refined_leg_joint_shift_px"] = round(joint_shift, 1)
                        legs_redrawn = joint_shift > 40.0
                    else:
                        face_record["legs_hidden_by_water"] = True
                        legs_redrawn = False
                    face_record["refine_preserved_legs"] = not legs_redrawn
                    if legs_redrawn:
                        refined = generated.copy()
                face_record["water_pass"] = ("reverted_legs_moved"
                                             if face_record.get("refine_preserved_legs") is False
                                             else "applied")
            cv2.imwrite(str(args.output / "surface_refine_outputs" / f"candidate_{index:02d}.jpg"), refined,
                        [cv2.IMWRITE_JPEG_QUALITY, 96])
        else:
            refined = generated

        refined = mild_interaction_sharpen(refined, edit_region, args.anatomy_sharpen)
        if args.anatomy_sharpen > 0:
            cv2.imwrite(str(args.output / "sharpness_outputs" / f"candidate_{index:02d}.jpg"),
                        refined, [cv2.IMWRITE_JPEG_QUALITY, 96])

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
                        "face_protection": face_record,
                        "frame": frame_path.name, "center": list(spot),
                        "swimmer_length_px": candidate_length,
                        "lora_scale": round(candidate_lora_scale, 3),
                        "mask": mask_record})
        water = (f" water_pass={face_record.get('water_pass', 'n/a')}"
                 f" mask={face_record.get('water_mask_source', 'n/a')}" if args.surface_refine else "")
        print(f"[candidate {index}] {pose_name} seed={seed} edge_error={edge_error:.3f}{water}",
              flush=True)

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
        "pose_detector_for_post_generation_mask_only": (str(args.face_detector)
                                                        if args.protect_generated_face else None),
        "anatomy_aware_water_mask": args.anatomy_aware_water_mask,
        "person_masks": False,
        "edit_region": "broad non-anatomical water region",
        "surface_refine_strength": args.surface_refine_strength,
        "reference_water_rise": args.reference_water_rise,
        "anatomy_sharpen": args.anatomy_sharpen,
        "surface_refine_enabled": args.surface_refine,
        "surface_refine_prompt": SURFACE_REFINE_PROMPT,
        "postprocess": ("broad anatomy-aligned water pass; preserve first-pass pixels outside that mask; "
                        "mild unsharp inside interaction region; restore RipVIS outside it"
                        if args.anatomy_aware_water_mask else
                        "mild unsharp inside broad interaction region; original RipVIS restored outside it"
                        if args.anatomy_sharpen > 0 else
                        "original RipVIS restored outside broad edit region; no person alpha, veil, recolouring, or sharpening"),
        "lora_path": str(args.lora_path),
        "lora_scale": args.lora_scale,
        "guidance_scale": args.guidance_scale,
        "life_jacket_requested": bool(args.life_jacket and not is_reference_profile),
        "view": args.view,
        "pose_variant_prompts": args.pose_variant_prompts,
        "anatomy_prompt_bank": args.anatomy_prompt_bank,
        "pose_offset": args.pose_offset,
        "seed_stride": args.seed_stride,
        "testing_profile": args.testing_profile,
        "reference_mask_source": (str(REFERENCE_RUN / "edit_regions" / "candidate_09.png")
                                  if is_reference_profile else None),
        "negative_prompt": (NEGATIVE if is_reference_profile or args.life_jacket
                            else f"{NEGATIVE}, life jacket"),
        "generation_size": generation_size,
        "final_swimmer_length_px": args.swimmer_length,
        "frame_stride": args.frame_stride,
        "frame_name_filter": args.frame_name,
        "all_ripvis_videos": args.all_ripvis_videos,
        "reference_fixed_spot": args.reference_fixed_spot,
        "frames": [path.name for path in frame_paths],
        "candidates": records,
    }, indent=2))
    if args.surface_refine:
        outcomes = {}
        for record in records:
            outcome = record["face_protection"].get("water_pass", "n/a")
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
        print(f"[water pass] {outcomes}", flush=True)
    print(f"[done] {len(candidates)} native-inpaint candidates saved in {args.output}", flush=True)


if __name__ == "__main__":
    main()
