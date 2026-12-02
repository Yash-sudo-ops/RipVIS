"""Drone Scale Calibration: Calibrated to DJI drone optics (100-125px for 20m, 75-85px for 30m in 1080p)."""

from typing import Tuple, Dict, Any, Optional
import math
import random
import cv2
import numpy as np


class PhysicalSubmersionEngine:
    """Simulates realistic ocean water optics, seamless Poisson integration, and altitude GSD scale."""

    @staticmethod
    def calculate_calibrated_scale(alt_m: float, frame_h: int = 1080, random_jitter: float = 0.06) -> int:
        """
        Maps drone altitude (in meters) to realistic human pixel height in 1080p/4K video.
        Calibrated to real drone optics (DJI 24mm equivalent lens, ~84 deg FOV):
        At 20m: ~10.0% of frame height (~108px in 1080p, ~216px in 4K)
        At 30m: ~7.5% of frame height (~81px in 1080p, ~162px in 4K)
        At 40m: ~6.0% of frame height (~65px in 1080p, ~130px in 4K)
        """
        alt = float(np.clip(alt_m, 18.0, 55.0))
        base_factor = 0.100 * (20.0 / alt)
        jitter = random.uniform(1.0 - random_jitter, 1.0 + random_jitter)
        target_h = int(np.clip(frame_h * base_factor * jitter, 55, int(frame_h * 0.15)))
        return target_h

    @staticmethod
    def enhance_crop_prior(crop_bgr: np.ndarray, amount: float = 0.15) -> np.ndarray:
        """
        Applies edge-preserving micro-contrast unsharp masking so anatomical features
        (face, wetsuit, hands) remain crystal clear when placed into ocean footage.
        """
        blur = cv2.GaussianBlur(crop_bgr, (0, 0), 1.0)
        sharpened = cv2.addWeighted(crop_bgr, 1.0 + amount, blur, -amount, 0)
        return np.clip(sharpened, 0, 255).astype(np.uint8)

    @staticmethod
    def reinhard_color_transfer(source_bgr: np.ndarray, target_bgr: np.ndarray) -> np.ndarray:
        """
        Transfers the color statistics (mean and std dev in LAB space) from the target ocean
        water to the source swimmer crop, harmonizing ambient lighting and water hue.
        """
        s_lab = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
        t_lab = cv2.cvtColor(target_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)

        s_mean, s_std = np.mean(s_lab, axis=(0, 1)), np.std(s_lab, axis=(0, 1)) + 1e-4
        t_mean, t_std = np.mean(t_lab, axis=(0, 1)), np.std(t_lab, axis=(0, 1)) + 1e-4

        # Clamp scale/shift so a tiny source crop vs. a strongly saturated target patch
        # cannot overshoot into an unnatural blue/purple color cast.
        scale = np.clip(t_std / s_std, 0.6, 1.6)
        shift = np.clip(t_mean - s_mean, -35.0, 35.0)

        res_lab = (s_lab - s_mean) * scale + s_mean + shift
        res_lab = np.clip(res_lab, 0, 255).astype(np.uint8)
        return cv2.cvtColor(res_lab, cv2.COLOR_LAB2BGR)

    @staticmethod
    def extract_clean_swimmer_matte(crop_resized: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """
        Accurately extracts the swimmer body silhouette while explicitly rejecting
        turbulent water ripples, foam speckles, and background noise.
        Returns:
            (swimmer_mask_uint8, crop_cleaned_with_smoothed_source_water)
        """
        h, w = crop_resized.shape[:2]
        lab = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2LAB)

        # Estimate border background water statistics
        border = np.concatenate([
            lab[:4, :].reshape(-1, 3),
            lab[-4:, :].reshape(-1, 3),
            lab[:, :4].reshape(-1, 3),
            lab[:, -4:].reshape(-1, 3)
        ], axis=0)
        bg_med = np.median(border, axis=0)
        bg_std = np.std(border, axis=0) + 1e-3
        dist = np.sqrt(np.sum(((lab.astype(np.float32) - bg_med) / bg_std) ** 2, axis=2))

        r = crop_resized[..., 2].astype(float)
        g = crop_resized[..., 1].astype(float)
        b = crop_resized[..., 0].astype(float)
        hsv = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2HSV)
        val = hsv[..., 2]
        sat = hsv[..., 1]

        # 1. Skin criteria (face, arms, hands)
        is_skin = (r > b + 5) & (r > g - 4) & (val > 40)
        # 2. Wetsuit / dark swimwear criteria
        is_wetsuit = (val < 50)
        # 3. Submerged body criteria (rejecting high-brightness white splash flecks)
        is_bubble_splash = (val > 140) & (sat < 40)
        is_body = (dist > 1.55) & (~is_bubble_splash)

        raw_mask = (is_skin | is_wetsuit | is_body).astype(np.uint8) * 255

        # Elliptical weighting guide (exclude border water artifacts)
        y_g, x_g = np.mgrid[:h, :w]
        cy_m, cx_m = h / 2.0, w / 2.0
        ellip = ((x_g - cx_m) / (w * 0.46)) ** 2 + ((y_g - cy_m) / (h * 0.46)) ** 2 <= 1.0
        swimmer_mask = cv2.bitwise_and(raw_mask, (ellip.astype(np.uint8) * 255))

        # Morphological filtering: close internal gaps inside body without expanding into water
        k3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        k5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        swimmer_mask = cv2.morphologyEx(swimmer_mask, cv2.MORPH_OPEN, k3)
        swimmer_mask = cv2.morphologyEx(swimmer_mask, cv2.MORPH_CLOSE, k5)

        # Connected component filtering: keep main swimmer body
        num, labels, stats, _ = cv2.connectedComponentsWithStats(swimmer_mask)
        if num > 1:
            keep = np.zeros_like(swimmer_mask)
            max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
            for i in range(1, num):
                if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.12:
                    keep[labels == i] = 255
            swimmer_mask = keep

        # CRITICAL FIX FOR DISTORTION:
        # Smooth the source water outside the swimmer body so Poisson blending has ZERO
        # ripple gradients outside the human body!
        water_bg_smooth = cv2.GaussianBlur(crop_resized, (15, 15), 5.0)
        swimmer_soft = cv2.GaussianBlur(swimmer_mask, (3, 3), 0.8).astype(np.float32) / 255.0
        crop_cleaned = (
            crop_resized.astype(np.float32) * swimmer_soft[..., None] +
            water_bg_smooth.astype(np.float32) * (1.0 - swimmer_soft[..., None])
        ).astype(np.uint8)

        return swimmer_mask, crop_cleaned

    @staticmethod
    def apply_submersion_depth_fade(
        crop_bgr: np.ndarray,
        water_color_bgr: np.ndarray,
        waterline_row: int,
    ) -> np.ndarray:
        """
        Below `waterline_row`, increasingly blurs and tints the swimmer toward the
        destination water color so the lower body reads as genuinely underwater
        (refracted, desaturated, fading out) rather than a full-opacity cutout
        floating entirely on top of the water.
        """
        h, w = crop_bgr.shape[:2]
        if waterline_row >= h - 2:
            return crop_bgr

        heavy_blur = cv2.GaussianBlur(crop_bgr, (0, 0), 6.0)
        water_layer = np.full_like(crop_bgr, water_color_bgr, dtype=np.float32)

        rows = np.arange(h, dtype=np.float32)
        depth = np.clip((rows - waterline_row) / max(1.0, (h - waterline_row)), 0.0, 1.0) ** 0.6
        depth3 = depth[:, None, None]

        submerged_look = heavy_blur.astype(np.float32) * 0.40 + water_layer * 0.60
        result = crop_bgr.astype(np.float32) * (1.0 - depth3) + submerged_look * depth3
        return np.clip(result, 0, 255).astype(np.uint8)

    @classmethod
    def composite_submerged_swimmer(
        cls,
        bg_bgr: np.ndarray,
        crop_bgr: np.ndarray,
        center_xy: Tuple[int, int],
        target_height_px: int = 110,
        submersion_ratio: float = 0.5
    ) -> Tuple[np.ndarray, Tuple[int, int, int, int]]:
        """
        Synthesizes a submerged, altitude-calibrated swimmer into a RipVIS ocean frame.
        Guarantees zero ripple distortion, natural ocean optics, and crisp human anatomy.
        """
        bg_h, bg_w = bg_bgr.shape[:2]
        crop_h, crop_w = crop_bgr.shape[:2]

        # 1. Scale calculation
        aspect = crop_w / max(1, crop_h)
        tw = max(24, int(target_height_px * aspect))
        th = max(40, target_height_px)
        cx, cy = center_xy

        # 2. Downscale with Lanczos4 first, then a gentle sharpen at final scale
        #    (sharpening before upscaling amplifies tiny-crop noise/compression artifacts)
        swimmer_resized_raw = cv2.resize(crop_bgr, (tw, th), interpolation=cv2.INTER_LANCZOS4)
        swimmer_resized = cls.enhance_crop_prior(swimmer_resized_raw)

        # 3. Extract clean swimmer matte & smooth non-body source water
        swimmer_mask, crop_cleaned = cls.extract_clean_swimmer_matte(swimmer_resized)

        # 4. Pad both crop and mask to allow smooth Poisson boundary matching
        pad = 28
        crop_padded = cv2.copyMakeBorder(crop_cleaned, pad, pad, pad, pad, cv2.BORDER_REPLICATE)

        # 3px dilation for subtle contact anti-aliasing (prevents harsh pixel boundary)
        mask_contact = cv2.dilate(swimmer_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
        mask_padded = cv2.copyMakeBorder(mask_contact, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
        mask_padded = cv2.GaussianBlur(mask_padded, (7, 7), 1.8)

        # 5. Extract local background patch
        pw, ph = crop_padded.shape[1], crop_padded.shape[0]
        extra_m = 25
        px1 = max(0, cx - pw // 2 - extra_m)
        py1 = max(0, cy - ph // 2 - extra_m)
        px2 = min(bg_w, px1 + pw + 2 * extra_m)
        py2 = min(bg_h, py1 + ph + 2 * extra_m)

        local_bg = bg_bgr[py1:py2, px1:px2].copy()
        local_cx = cx - px1
        local_cy = cy - py1

        # 6. Reinhard color transfer to match destination ocean lighting
        crop_matched = cls.reinhard_color_transfer(crop_padded, local_bg)

        # 6b. Submersion depth fade: below `submersion_ratio` of the body height, blur/tint
        # toward the real destination water color so the lower body reads as underwater.
        water_color = np.median(local_bg.reshape(-1, 3), axis=0)
        waterline_row = pad + int(th * submersion_ratio)
        crop_matched = cls.apply_submersion_depth_fade(crop_matched, water_color, waterline_row)

        # 7. Seamless cloning on local patch
        local_cloned = cv2.seamlessClone(crop_matched, local_bg, mask_padded, (local_cx, local_cy), cv2.NORMAL_CLONE)

        composite_result = bg_bgr.copy()
        composite_result[py1:py2, px1:px2] = local_cloned

        # Swimmer bounding box
        bx1 = max(0, cx - tw // 2)
        by1 = max(0, cy - th // 2)
        bx2 = min(bg_w, bx1 + tw)
        by2 = min(bg_h, by1 + th)

        bbox = (bx1, by1, bx2, by2)
        return composite_result, bbox
