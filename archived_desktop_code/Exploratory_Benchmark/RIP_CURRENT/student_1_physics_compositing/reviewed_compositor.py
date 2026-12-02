"""Mask-safe real-person compositing with a destination-water contact ring."""
from __future__ import annotations

from typing import Any, Dict, Tuple
import cv2
import numpy as np


def _tight_crop(image: np.ndarray, mask: np.ndarray, pad_fraction: float = .04):
    ys, xs = np.where(mask > 0)
    if len(ys) < 20:
        raise ValueError("body mask contains fewer than 20 pixels")
    extent = max(int(ys.max() - ys.min() + 1), int(xs.max() - xs.min() + 1))
    pad = max(2, round(extent * pad_fraction))
    y1, y2 = max(0, int(ys.min()) - pad), min(image.shape[0], int(ys.max()) + pad + 1)
    x1, x2 = max(0, int(xs.min()) - pad), min(image.shape[1], int(xs.max()) + pad + 1)
    return image[y1:y2, x1:x2], mask[y1:y2, x1:x2]


def _match_body_luminance(body: np.ndarray, mask: np.ndarray, destination: np.ndarray) -> np.ndarray:
    """Gently match lighting while preserving skin, vest, and suit chroma."""
    inside = mask > 0
    if inside.sum() < 20:
        return body
    src = cv2.cvtColor(body, cv2.COLOR_BGR2LAB).astype(np.float32)
    dst = cv2.cvtColor(destination, cv2.COLOR_BGR2LAB).astype(np.float32)
    sm, ss = float(src[..., 0][inside].mean()), float(src[..., 0][inside].std()) + 1e-4
    dm, ds = float(dst[..., 0].mean()), float(dst[..., 0].std()) + 1e-4
    adjusted = (src[..., 0] - sm) * np.clip(ds / ss, .8, 1.2) + dm
    src[..., 0] = .75 * src[..., 0] + .25 * adjusted
    return cv2.cvtColor(np.clip(src, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)


def composite_reviewed_swimmer(
    background: np.ndarray,
    source_crop: np.ndarray,
    source_body_mask: np.ndarray,
    center_xy: Tuple[int, int],
    target_extent_px: int,
    contact_strength: float = 1.0,
    detail_restore: float = .55,
    crisp_person: bool = False,
    esrgan_person: bool = False,
) -> Tuple[np.ndarray, Tuple[int, int, int, int], Dict[str, Any]]:
    """Paste only real person pixels; synthesize contact from destination water.

    Pixels outside body+contact ring are restored exactly, preventing a crop-
    water rectangle or source-water halo from entering the result.
    """
    body_crop, body_mask = _tight_crop(source_crop, source_body_mask)
    if esrgan_person:
        # Enhance only the reviewed swimmer crop before placement. The mask is
        # resized with nearest-neighbour interpolation, so ESRGAN cannot expand
        # the person silhouette or modify the target background.
        from src.generators import realesrgan_lite
        if not realesrgan_lite.load():
            raise RuntimeError(
                f"ESRGAN requested but weights are unavailable or incompatible: "
                f"{realesrgan_lite.WEIGHTS_PATH}"
            )
        body_crop = realesrgan_lite.upscale_x4(body_crop)
        body_mask = cv2.resize(
            body_mask, (body_crop.shape[1], body_crop.shape[0]),
            interpolation=cv2.INTER_NEAREST,
        )
    scale = float(target_extent_px) / max(body_crop.shape[:2])
    tw, th = max(8, round(body_crop.shape[1] * scale)), max(8, round(body_crop.shape[0] * scale))
    body = cv2.resize(body_crop, (tw, th), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LANCZOS4)
    if scale > 1.0:
        # A restrained unsharp mask compensates for resizing without inventing
        # texture or turning JPEG/water noise into a brittle outline.
        softened = cv2.GaussianBlur(body, (0, 0), .7)
        body = cv2.addWeighted(body, 1.12, softened, -.12, 0)
    if crisp_person:
        # A restrained source-only detail pass. No generated detail is added;
        # the reviewed body interior remains the real source crop.
        smooth = cv2.GaussianBlur(body, (0, 0), .65)
        body = cv2.addWeighted(body, 1.28, smooth, -.28, 0)
    hard = cv2.resize(body_mask, (tw, th), interpolation=cv2.INTER_NEAREST)
    hard = (hard > 127).astype(np.uint8) * 255
    h, w = background.shape[:2]
    cx = int(np.clip(center_xy[0], tw // 2 + 6, w - (tw - tw // 2) - 6))
    cy = int(np.clip(center_xy[1], th // 2 + 6, h - (th - th // 2) - 6))
    x1, y1 = cx - tw // 2, cy - th // 2
    x2, y2 = x1 + tw, y1 + th
    destination = background[y1:y2, x1:x2].copy()
    body = _match_body_luminance(body, hard, destination)

    # Keep a contract copy. OpenCV may rewrite its working clone mask, and that
    # must never enlarge the reviewed person silhouette or the editable area.
    hard_contract = hard.copy()

    # Wet optical contact: retain recognizable real-person pixels while mixing
    # a small amount of destination-water tone at the silhouette boundary.
    inside_edge = cv2.subtract(hard, cv2.erode(
        hard, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))))
    strength = float(np.clip(contact_strength, .5, 1.6))
    wetness = strength * (.04 * (hard_contract.astype(np.float32) / 255.0) +
                           .10 * (inside_edge.astype(np.float32) / 255.0))
    body = np.clip(body.astype(np.float32) * (1.0 - wetness[...,None]) +
                   destination.astype(np.float32) * wetness[...,None], 0, 255).astype(np.uint8)

    # Ported from Yashd1722/RIP_CURRENT's Poisson generator: clone against the
    # complete destination frame, then extract and feather only the tight body
    # patch. This discards the rectangular tone box produced by a raw clone.
    clone_mask = cv2.erode(hard_contract, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    if int((clone_mask > 0).sum()) < 20:
        clone_mask = hard_contract.copy()
    sigma = .55 if crisp_person else max(.8, target_extent_px * .012)
    alpha = cv2.GaussianBlur(hard_contract.astype(np.float32) / 255.0, (0, 0), sigma)[..., None]
    if crisp_person:
        # Keep the body crisp and photographic; the separate contact ring below
        # carries the water adaptation so clone blur cannot wash out anatomy.
        pasted = body.astype(np.float32) * alpha + destination.astype(np.float32) * (1.0 - alpha)
    else:
        cloned_frame = cv2.seamlessClone(body, background, clone_mask.copy(), (cx, cy), cv2.MIXED_CLONE)
        poisson = cloned_frame[y1:y2, x1:x2].astype(np.float32)
        pasted = poisson * alpha + destination.astype(np.float32) * (1.0 - alpha)

    # Restore a restrained amount of original high-frequency person detail in
    # the eroded core. The boundary remains entirely Poisson/feathered.
    core = cv2.erode(hard_contract, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    core_soft = cv2.GaussianBlur(core.astype(np.float32) / 255.0, (0, 0), .7)[..., None]
    restore = 1.0 if crisp_person else float(np.clip(detail_restore, .0, .75))
    pasted = pasted * (1.0 - restore * core_soft) + body.astype(np.float32) * (restore * core_soft)

    # Real water must cross the silhouette for the person to read as partially
    # submerged. Use highlight ridges already present in the destination patch,
    # rather than drawing synthetic stripes or making the entire person opaque.
    water_gray = cv2.cvtColor(destination, cv2.COLOR_BGR2GRAY).astype(np.float32)
    low = cv2.GaussianBlur(water_gray, (0, 0), 2.2)
    ridges = np.clip((water_gray - low) / 14.0, 0.0, 1.0)
    ridges = cv2.GaussianBlur(ridges, (5, 1), .8)
    body_unit = hard_contract.astype(np.float32) / 255.0
    edge_unit = inside_edge.astype(np.float32) / 255.0
    if crisp_person:
        # Let only a narrow edge band inherit water highlights; preserve detail
        # through the torso, head, and limbs.
        inner_band = cv2.subtract(hard_contract, cv2.erode(
            hard_contract, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))))
        inner_unit = inner_band.astype(np.float32) / 255.0
        water_over_body = np.clip(strength * (body_unit * .006 + inner_unit * .045 * ridges), 0.0, .065)
    else:
        water_over_body = np.clip(strength * (body_unit * (.02 + .14 * ridges) + .06 * edge_unit),
                                  0.0, .28)
    pasted = (pasted * (1.0 - water_over_body[..., None]) +
              destination.astype(np.float32) * water_over_body[..., None])

    # Immediate water contact comes from the destination itself: slightly
    # displaced/highlighted local ripples in a narrow ring, never source water.
    ring_width = max(5, round(target_extent_px * .065)) | 1
    expanded = cv2.dilate(hard_contract, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ring_width, ring_width)))
    ring = cv2.subtract(expanded, hard_contract)
    ring_alpha = cv2.GaussianBlur(ring.astype(np.float32) / 255.0, (0, 0), max(.7, ring_width / 3))[..., None]
    shifted = np.roll(destination, shift=2, axis=1).astype(np.float32)
    local_contact = .76 * destination.astype(np.float32) + .24 * shifted
    local_contact += (7.0 * ridges[..., None])
    ring_mix = min(.44, .30 * strength)
    contact = pasted * (1.0 - ring_mix * ring_alpha) + local_contact * (ring_mix * ring_alpha)

    output = background.copy()
    output[y1:y2, x1:x2] = np.clip(contact, 0, 255).astype(np.uint8)
    full_body = np.zeros((h, w), np.uint8); full_body[y1:y2, x1:x2] = hard_contract
    full_ring = np.zeros((h, w), np.uint8); full_ring[y1:y2, x1:x2] = ring
    allowed = (full_body > 0) | (full_ring > 0)
    # Exact preservation is a contract, not an approximate blend property.
    output[~allowed] = background[~allowed]
    ys, xs = np.where(full_body > 0)
    bbox = (int(xs.min()), int(ys.min()), int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1))
    outside_diff = int(np.abs(output.astype(np.int16) - background.astype(np.int16))[~allowed].max(initial=0))
    return output, bbox, {"body_mask": full_body, "contact_ring": full_ring,
                          "water_over_body": water_over_body,
                          "untouched_mask": (~allowed).astype(np.uint8) * 255,
                          "outside_max_abs_difference": outside_diff,
                          "person_pixels": "real source-crop pixels",
                          "person_enhancement": "Real-ESRGAN x4plus" if esrgan_person else "none"}
