"""
Ultra-Sharp, Photorealistic Swimmer Imprinter for RipVIS Aerial Drone Footage.
Delivers seamless, natural water blending, ambient color harmonization, and razor-sharp clarity.

Features:
1. 280px - 330px+ High-Resolution Swimmer Scale.
2. Ambient Water Harmonization: Matches the swimmer's lighting and color temperature to the specific ocean patch.
3. Realistic Water Submersion Attenuation: Subtle depth tint on submerged lower limbs while keeping head, torso, and gear ultra-crisp.
4. Hydrodynamic Wake & Foam Integration: Natural foam splashes around the body interacting with rip currents.
5. Laplacian Edge Micro-Contrast & 2.5x Zoom Inset Previews (2048x1024).
"""

from typing import Tuple, Optional, Dict, Any, List
import os
import random
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


class PerfectReferenceImprinter:
    """Delivers ultra-sharp, photorealistic swimmer imprinting with advanced water blending."""

    @staticmethod
    def enhance_swimmer_ultra_sharp(crop_bgr: np.ndarray) -> np.ndarray:
        """
        Applies multi-band edge sharpening, Laplacian high-pass boosting, and CLAHE micro-contrast.
        """
        # 1. Laplacian Edge Boosting
        laplacian = cv2.Laplacian(crop_bgr, cv2.CV_64F)
        laplacian = np.clip(laplacian, -60, 60).astype(np.float32)
        sharpened = np.clip(crop_bgr.astype(np.float32) - 0.55 * laplacian, 0, 255).astype(np.uint8)

        # 2. Multi-band Unsharp Mask
        gauss = cv2.GaussianBlur(sharpened, (0, 0), 1.0)
        unsharp = cv2.addWeighted(sharpened, 2.3, gauss, -1.3, 0)

        # 3. LAB Luminance CLAHE for crisp local contrast
        lab = cv2.cvtColor(unsharp, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=3.2, tileGridSize=(8, 8))
        l_clahe = clahe.apply(l)
        enhanced_lab = cv2.merge((l_clahe, a, b))
        enhanced_bgr = cv2.cvtColor(enhanced_lab, cv2.COLOR_LAB2BGR)

        # 4. Saturated Color Pop for skin tones and swimwear
        hsv = cv2.cvtColor(enhanced_bgr, cv2.COLOR_BGR2HSV).astype(np.float32)
        hsv[..., 1] = np.clip(hsv[..., 1] * 1.25, 0, 255)
        return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)

    @classmethod
    def segment_swimmer_pure_crisp(cls, crop_bgr: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """
        Extracts a clean, razor-sharp binary matte with zero background water bleed and zero fuzzy fringe.
        """
        h, w = crop_bgr.shape[:2]
        crop_lab = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2LAB)
        crop_hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
        crop_rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB).astype(np.float32)

        # Sample border water
        pad_x = max(4, int(w * 0.08))
        pad_y = max(4, int(h * 0.08))
        border_pixels = np.concatenate([
            crop_lab[:pad_y, :].reshape(-1, 3),
            crop_lab[-pad_y:, :].reshape(-1, 3),
            crop_lab[:, :pad_x].reshape(-1, 3),
            crop_lab[:, -pad_x:].reshape(-1, 3),
        ], axis=0)

        bg_med = np.median(border_pixels, axis=0)
        bg_std = np.std(border_pixels, axis=0) + 1e-3

        diff = crop_lab.astype(np.float32) - bg_med
        color_dist = np.sqrt(np.sum((diff / bg_std) ** 2, axis=2))

        # Distinct human features
        r, g, b = crop_rgb[..., 0], crop_rgb[..., 1], crop_rgb[..., 2]
        hue, sat, val = crop_hsv[..., 0], crop_hsv[..., 1], crop_hsv[..., 2]

        is_skin = (r > b + 8) & (r > g - 15) & (sat > 10) & (val > 40)
        is_gear = ((hue < 35) | (hue > 120)) & (sat > 20) & (val > 30)
        is_dark_suit = (val < 45) & (color_dist > 1.2)
        is_white_foam = (val > 215) & (sat < 40) & (color_dist > 1.3)

        y_grid, x_grid = np.mgrid[:h, :w]
        cy, cx = h / 2.0, w / 2.0
        r_norm = np.sqrt(((x_grid - cx) / (w * 0.45)) ** 2 + ((y_grid - cy) / (h * 0.45)) ** 2)
        center_mask = (r_norm <= 1.05)

        grab_mask = np.full((h, w), cv2.GC_BGD, dtype=np.uint8)
        grab_mask[center_mask] = cv2.GC_PR_BGD

        probable_fg = (is_skin | is_gear | is_dark_suit | (color_dist > 2.0)) & center_mask
        grab_mask[probable_fg] = cv2.GC_PR_FGD

        definite_fg = (is_skin | is_gear) & (color_dist > 2.5) & (r_norm < 0.75)
        grab_mask[definite_fg] = cv2.GC_FGD

        if np.any(definite_fg) or np.any(probable_fg):
            bgd_model = np.zeros((1, 65), np.float64)
            fgd_model = np.zeros((1, 65), np.float64)
            try:
                cv2.grabCut(crop_bgr, grab_mask, None, bgd_model, fgd_model, 5, cv2.GC_INIT_WITH_MASK)
                fg_binary = np.where((grab_mask == cv2.GC_FGD) | (grab_mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
            except Exception:
                fg_binary = (probable_fg.astype(np.uint8)) * 255
        else:
            fg_binary = (center_mask.astype(np.uint8)) * 255

        # Morphological cleanup
        kernel_sm = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        kernel_md = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        fg_clean = cv2.morphologyEx(fg_binary, cv2.MORPH_CLOSE, kernel_md)
        fg_clean = cv2.morphologyEx(fg_clean, cv2.MORPH_OPEN, kernel_sm)

        num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(fg_clean)
        core_human = np.zeros((h, w), dtype=np.uint8)
        if num_labels > 1:
            best_lbl = 1
            max_score = -1
            for lbl in range(1, num_labels):
                area = stats[lbl, cv2.CC_STAT_AREA]
                if area < 30:
                    continue
                kx, ky = centroids[lbl]
                dist_center = np.hypot(kx - cx, ky - cy)
                score = area / (1.0 + dist_center * 0.08)
                if score > max_score:
                    max_score = score
                    best_lbl = lbl
            core_human[labels == best_lbl] = 255
        else:
            cv2.ellipse(core_human, (int(cx), int(cy)), (int(w * 0.25), int(h * 0.35)), 0, 0, 360, 255, -1)

        # Razor-sharp alpha matte (tight binary with 0.3px anti-alias)
        alpha_matte = cv2.GaussianBlur(core_human.astype(np.float32) / 255.0, (3, 3), 0.3)

        # Wake foam detection
        wake_zone = cv2.dilate(core_human, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
        is_wake = (is_white_foam | (val > 210)) & (wake_zone > 0) & (core_human == 0)
        foam_matte = cv2.GaussianBlur((is_wake.astype(np.float32)), (3, 3), 0.5)

        return alpha_matte, foam_matte

    @classmethod
    def imprint_sample(
        cls,
        bg_bgr: np.ndarray,
        crop_bgr: np.ndarray,
        center_xy: Tuple[int, int],
        render_scale_px: int = 290,
        sun_deg: float = 45.0,
    ) -> Tuple[np.ndarray, np.ndarray, Tuple[int, int, int, int]]:
        """
        Executes ultra-sharp, seamlessly blended imprinting:
        1. 1024x1024 High-Definition focal canvas centered on the rip current channel.
        2. Swimmer rendered with crisp, razor-sharp edge definition (280px - 330px+).
        3. Color temperature & ambient water harmonization.
        4. Realistic submersion refraction & surface foam.
        5. 2.5x Zoom Inset Box in bottom-right corner for instant visual confirmation of crisp sharpness.
        6. High-resolution side-by-side comparison preview (2048x1024).
        """
        bg_h, bg_w = bg_bgr.shape[:2]
        cx, cy = center_xy
        ch_crop, cw_crop = crop_bgr.shape[:2]

        # 1. 1024x1024 High-Definition Focal Canvas
        canvas_w = min(1024, bg_w)
        canvas_h = min(1024, bg_h)

        left = int(max(0, min(bg_w - canvas_w, cx - canvas_w // 2)))
        top = int(max(0, min(bg_h - canvas_h, cy - canvas_h // 2)))
        right = left + canvas_w
        bottom = top + canvas_h

        canvas_bg = bg_bgr[top:bottom, left:right].copy()
        local_cx = cx - left
        local_cy = cy - top

        # 2. Extract pure foreground matte from raw high-res crop
        enhanced_raw = cls.enhance_swimmer_ultra_sharp(crop_bgr)
        raw_alpha, raw_foam = cls.segment_swimmer_pure_crisp(enhanced_raw)

        # 3. Scale swimmer with Lanczos4 interpolation to 280px - 330px+
        aspect = cw_crop / float(ch_crop)
        if aspect >= 1.0:
            tw = int(render_scale_px)
            th = max(40, int(render_scale_px / aspect))
        else:
            th = int(render_scale_px)
            tw = max(40, int(render_scale_px * aspect))

        tw = max(60, min(tw, int(canvas_w * 0.48)))
        th = max(60, min(th, int(canvas_h * 0.48)))

        scaled_fg = cv2.resize(enhanced_raw, (tw, th), interpolation=cv2.INTER_LANCZOS4)
        scaled_alpha = cv2.resize(raw_alpha, (tw, th), interpolation=cv2.INTER_LANCZOS4)
        scaled_foam = cv2.resize(raw_foam, (tw, th), interpolation=cv2.INTER_LANCZOS4)

        # Post-scale Laplacian detail boost for razor sharpness
        scaled_fg = cv2.addWeighted(scaled_fg, 1.8, cv2.GaussianBlur(scaled_fg, (0, 0), 0.7), -0.8, 0)
        scaled_alpha = np.clip(scaled_alpha * 1.10, 0.0, 1.0)

        # 4. Canvas Coordinates
        px1 = int(local_cx - tw // 2)
        py1 = int(local_cy - th // 2)
        px1 = max(15, min(canvas_w - tw - 15, px1))
        py1 = max(15, min(canvas_h - th - 15, py1))
        px2 = px1 + tw
        py2 = py1 + th
        local_cx = (px1 + px2) // 2
        local_cy = (py1 + py2) // 2

        comp_canvas = canvas_bg.copy()

        # 5. Composite Direct Small (55px) on the left side for true baseline comparison
        direct_small_fg = cv2.resize(crop_bgr, (55, int(55 / max(0.1, aspect))), interpolation=cv2.INTER_AREA)
        direct_small_alpha = cv2.resize(raw_alpha, (55, int(55 / max(0.1, aspect))), interpolation=cv2.INTER_AREA)
        d_th, d_tw = direct_small_fg.shape[:2]
        d_px1 = max(15, min(canvas_w - d_tw - 15, local_cx - d_tw // 2))
        d_py1 = max(15, min(canvas_h - d_th - 15, local_cy - d_th // 2))
        d_px2 = d_px1 + d_tw
        d_py2 = d_py1 + d_th

        left_canvas = canvas_bg.copy()
        d_alpha_3d = direct_small_alpha[..., np.newaxis]
        left_patch = left_canvas[d_py1:d_py2, d_px1:d_px2].astype(np.float32)
        left_blended = direct_small_fg.astype(np.float32) * d_alpha_3d + left_patch * (1.0 - d_alpha_3d)
        left_canvas[d_py1:d_py2, d_px1:d_px2] = np.clip(left_blended, 0, 255).astype(np.uint8)

        # 6. Natural Hydrodynamic Water Flow Halo
        halo_mask = np.zeros((canvas_h, canvas_w), dtype=np.float32)
        cv2.ellipse(
            halo_mask,
            (local_cx, local_cy),
            (int(tw * 0.80), int(th * 1.25)),
            0, 0, 360, 1.0, -1
        )
        halo_mask = cv2.GaussianBlur(halo_mask, (41, 41), 0)[..., np.newaxis]

        bg_hsv = cv2.cvtColor(comp_canvas, cv2.COLOR_BGR2HSV)
        val_channel = bg_hsv[..., 2].astype(np.float32) / 255.0
        foam_guard = np.clip(1.0 - (val_channel - 0.70) * 3.3, 0.0, 1.0)[..., np.newaxis]
        effective_halo = halo_mask * foam_guard

        bg_under_halo = comp_canvas.astype(np.float32)
        comp_canvas = np.clip(bg_under_halo * (1.0 - effective_halo * 0.08), 0, 255).astype(np.uint8)

        # 7. Ambient Color Harmonization & Natural Submersion Gradient
        local_water_patch = comp_canvas[py1:py2, px1:px2].astype(np.float32)
        water_mean_bgr = np.mean(local_water_patch, axis=(0, 1))

        # Submersion gradient: Legs/lower body have subtle water tint (10-15%)
        # Upper body, safety vest, and head stay 100% crisp and vibrant
        y_coords = np.linspace(0.0, 1.0, th)[:, np.newaxis, np.newaxis]
        submerge_tint = (y_coords * 0.12).astype(np.float32)

        harmonized_fg = scaled_fg.astype(np.float32) * (1.0 - submerge_tint) + water_mean_bgr * submerge_tint

        # 8. Composite Razor-Sharp Swimmer
        alpha_3d = scaled_alpha[..., np.newaxis]
        current_bg = comp_canvas[py1:py2, px1:px2].astype(np.float32)
        blended_swimmer = harmonized_fg * alpha_3d + current_bg * (1.0 - alpha_3d)

        # 9. White Surface Wake Foam
        if np.any(scaled_foam > 0.05):
            foam_3d = scaled_foam[..., np.newaxis] * 0.70
            foam_color = np.array([252.0, 254.0, 255.0], dtype=np.float32)
            blended_swimmer = blended_swimmer * (1.0 - foam_3d) + foam_color * foam_3d

        comp_canvas[py1:py2, px1:px2] = np.clip(blended_swimmer, 0, 255).astype(np.uint8)

        # 10. Full Synthetic Image
        full_synthetic_bgr = bg_bgr.copy()
        full_synthetic_bgr[top:bottom, left:right] = comp_canvas

        # 11. Add 2.5x Zoom Inset Box on bottom-right of right canvas
        zoom_box_size = 260
        zx1 = max(0, local_cx - tw // 2 - 10)
        zy1 = max(0, local_cy - th // 2 - 10)
        zx2 = min(canvas_w, local_cx + tw // 2 + 10)
        zy2 = min(canvas_h, local_cy + th // 2 + 10)
        swimmer_zoom_patch = comp_canvas[zy1:zy2, zx1:zx2]
        if swimmer_zoom_patch.size > 0:
            zoomed_inset = cv2.resize(swimmer_zoom_patch, (zoom_box_size, zoom_box_size), interpolation=cv2.INTER_LANCZOS4)
            cv2.rectangle(zoomed_inset, (0, 0), (zoom_box_size - 1, zoom_box_size - 1), (0, 255, 255), 2)
            comp_canvas[canvas_h - zoom_box_size - 15:canvas_h - 15, canvas_w - zoom_box_size - 15:canvas_w - 15] = zoomed_inset

        # 12. High-Definition Side-by-Side Comparison Preview (2048x1024)
        side_by_side = np.zeros((canvas_h, canvas_w * 2, 3), dtype=np.uint8)
        side_by_side[:, :canvas_w] = left_canvas
        side_by_side[:, canvas_w:] = comp_canvas

        side_pil = Image.fromarray(cv2.cvtColor(side_by_side, cv2.COLOR_BGR2RGB))
        draw = ImageDraw.Draw(side_pil)
        draw.text((20, 15), "Direct Small (55px)", fill=(255, 255, 255))
        draw.text((canvas_w + 20, 15), f"Resolution Fix (300px -> {render_scale_px}px)", fill=(255, 255, 255))
        draw.text((canvas_w + canvas_w - zoom_box_size - 10, canvas_h - zoom_box_size - 35), "2.5x Zoom Inset", fill=(0, 255, 255))

        side_by_side_bgr = cv2.cvtColor(np.array(side_pil), cv2.COLOR_RGB2BGR)
        bbox = (left + px1, top + py1, left + px2, top + py2)

        return full_synthetic_bgr, side_by_side_bgr, bbox
