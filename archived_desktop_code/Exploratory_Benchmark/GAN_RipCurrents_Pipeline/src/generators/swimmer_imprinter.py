"""
Resolution-Fix Swimmer Imprinting Engine for Aerial Rip-Current Imagery.

Implements:
1. Resolution Fix: Swimmers rendered at high resolution (300px) with rich anatomical details,
   then downscaled to target size with Lanczos interpolation and feathered Gaussian blending.
2. Realistic water interaction: Surface arms/torso/head with crisp contrast + submerged lower body
   with subtle water refraction + dynamic white foam wake trails.
3. Clean output image + Zoom-Inset preview image generator for immediate visual inspection.
"""

from typing import Tuple, Dict, Any, Optional
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter


class SwimmerWaterImprinter:
    """Imprints real human swimmers into ocean and rip current waters with the Resolution Fix."""

    def __init__(self, canonical_render_px: int = 300):
        self.canonical_render_px = canonical_render_px

    @staticmethod
    def match_color_subtle(
        swimmer_bgr: np.ndarray,
        water_bgr: np.ndarray,
        mask: np.ndarray,
    ) -> np.ndarray:
        """
        Gently harmonizes ambient lighting with the surrounding water while strictly
        preserving human skin tones, swimwear colors, and contrast.
        """
        src_lab = cv2.cvtColor(swimmer_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
        tpl_lab = cv2.cvtColor(water_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)

        tpl_mean = np.mean(tpl_lab, axis=(0, 1), keepdims=True)
        tpl_std = np.maximum(np.std(tpl_lab, axis=(0, 1), keepdims=True), 1e-5)

        valid = mask > 50
        if np.any(valid):
            src_mean = np.mean(src_lab[valid], axis=0, keepdims=True).reshape(1, 1, 3)
            src_std = np.maximum(np.std(src_lab[valid], axis=0, keepdims=True).reshape(1, 1, 3), 1e-5)
        else:
            src_mean = np.mean(src_lab, axis=(0, 1), keepdims=True)
            src_std = np.maximum(np.std(src_lab, axis=(0, 1), keepdims=True), 1e-5)

        # Subtle ambient tint: 85% original vibrant skin/apparel tone, 15% ambient water lighting
        harmonized = (src_lab - src_mean) * (tpl_std / src_std) + tpl_mean
        blended_lab = 0.85 * src_lab + 0.15 * harmonized

        return cv2.cvtColor(np.clip(blended_lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)

    def render_swimmer_high_res(
        self,
        crop_bgr: np.ndarray,
        body_mask: np.ndarray,
        water_patch_bgr: np.ndarray,
        swim_angle_rad: float = 0.0,
        rip_flow_rad: float = 0.0,
    ) -> Tuple[np.ndarray, np.ndarray]:
        """
        Renders the human swimmer at high resolution (300px) with rich anatomical details,
        underwater depth gradient, and dynamic white wake trail.
        """
        crop_h, crop_w = crop_bgr.shape[:2]
        aspect = crop_w / max(1, crop_h)

        render_h = self.canonical_render_px
        render_w = max(30, int(render_h * aspect))

        # 1. Scale crop and mask to canonical 300px render size
        swimmer_300 = cv2.resize(crop_bgr, (render_w, render_h), interpolation=cv2.INTER_LANCZOS4)
        mask_300 = cv2.resize(body_mask, (render_w, render_h), interpolation=cv2.INTER_LINEAR)

        # 2. Local contrast and skin tone enhancement on 300px render
        swimmer_matched = self.match_color_subtle(swimmer_300, water_patch_bgr, mask_300)

        # 3. Add directional underwater depth gradient
        y_coords, x_coords = np.mgrid[0:render_h, 0:render_w]
        proj = (x_coords - render_w / 2) * np.cos(swim_angle_rad) + (y_coords - render_h / 2) * np.sin(swim_angle_rad)
        depth = (proj - proj.min()) / max(1e-5, (proj.max() - proj.min()))

        water_avg = np.mean(water_patch_bgr, axis=(0, 1), keepdims=True)
        # Moderate attenuation: only 25% tint on lower submerged limbs, 0% on surface torso/arms
        submerge_weight = np.clip(0.35 * (1.0 - depth), 0.0, 0.35)[:, :, np.newaxis]
        attenuated = (
            swimmer_matched.astype(np.float32) * (1.0 - submerge_weight) +
            water_avg * submerge_weight
        ).astype(np.uint8)

        # 4. Generate dynamic white water wake and ripples on a padded canvas
        pad = int(render_h * 0.4)
        canvas_h = render_h + pad * 2
        canvas_w = render_w + pad * 2

        canvas_rgb = np.zeros((canvas_h, canvas_w, 3), dtype=np.uint8)
        canvas_alpha = np.zeros((canvas_h, canvas_w), dtype=np.float32)

        cx, cy = canvas_w // 2, canvas_h // 2

        # Draw white wake ellipse around body
        axes = (int(render_w * 0.7), int(render_h * 0.75))
        angle_deg = np.degrees(swim_angle_rad)
        cv2.ellipse(canvas_alpha, (cx, cy), axes, angle_deg, 0, 360, 0.4, -1)

        # Draw trailing wake along rip flow direction
        trail_len = int(render_h * 0.8)
        tx = int(cx - np.cos(rip_flow_rad) * trail_len)
        ty = int(cy - np.sin(rip_flow_rad) * trail_len)
        cv2.line(canvas_alpha, (cx, cy), (tx, ty), 0.55, thickness=int(render_w * 0.45))

        # Soft Gaussian blur on wake
        canvas_alpha = cv2.GaussianBlur(canvas_alpha, (35, 35), 0)
        canvas_rgb[:] = np.array([240, 248, 252], dtype=np.uint8)  # White sea foam color

        # 5. Composite swimmer onto high-res canvas
        x1, y1 = pad, pad
        x2, y2 = x1 + render_w, y1 + render_h

        swimmer_alpha_f = (mask_300.astype(np.float32) / 255.0)
        swimmer_alpha_f = cv2.GaussianBlur(swimmer_alpha_f, (5, 5), 0)

        # Place swimmer on canvas
        roi_rgb = canvas_rgb[y1:y2, x1:x2]
        roi_alpha = canvas_alpha[y1:y2, x1:x2]

        combined_roi_rgb = (
            attenuated.astype(np.float32) * swimmer_alpha_f[:, :, np.newaxis] +
            roi_rgb.astype(np.float32) * (1.0 - swimmer_alpha_f[:, :, np.newaxis])
        ).astype(np.uint8)

        combined_roi_alpha = np.clip(swimmer_alpha_f + roi_alpha * (1.0 - swimmer_alpha_f), 0.0, 1.0)

        canvas_rgb[y1:y2, x1:x2] = combined_roi_rgb
        canvas_alpha[y1:y2, x1:x2] = combined_roi_alpha

        return canvas_rgb, canvas_alpha

    def imprint_swimmer_with_resolution_fix(
        self,
        bg_frame: np.ndarray,
        swimmer_crop: np.ndarray,
        body_mask: np.ndarray,
        center_xy: Tuple[int, int],
        target_height_px: int = 75,
        swim_angle_rad: float = 0.0,
        rip_flow_rad: float = 0.0,
    ) -> Tuple[np.ndarray, Tuple[int, int, int, int]]:
        """
        Imprints the human swimmer using the 300px -> target_px Resolution Fix.
        Returns:
            composite_frame (np.ndarray): Full HD/4K frame with clearly visible imprinted swimmer
            bbox (Tuple[int, int, int, int]): [x1, y1, x2, y2]
        """
        bg_h, bg_w = bg_frame.shape[:2]
        cx, cy = center_xy

        # 1. Sample surrounding water patch for lighting reference
        patch_r = 80
        px1, py1 = max(0, cx - patch_r), max(0, cy - patch_r)
        px2, py2 = min(bg_w, cx + patch_r), min(bg_h, cy + patch_r)
        water_patch = bg_frame[py1:py2, px1:px2]

        # 2. Render high-res 300px swimmer canvas
        high_res_rgb, high_res_alpha = self.render_swimmer_high_res(
            crop_bgr=swimmer_crop,
            body_mask=body_mask,
            water_patch_bgr=water_patch,
            swim_angle_rad=swim_angle_rad,
            rip_flow_rad=rip_flow_rad,
        )

        # 3. Downscale from 300px render to target scale with Lanczos interpolation
        scale = target_height_px / float(self.canonical_render_px)
        dst_h = max(20, int(high_res_rgb.shape[0] * scale))
        dst_w = max(20, int(high_res_rgb.shape[1] * scale))

        downscaled_rgb = cv2.resize(high_res_rgb, (dst_w, dst_h), interpolation=cv2.INTER_LANCZOS4)
        downscaled_alpha = cv2.resize(high_res_alpha, (dst_w, dst_h), interpolation=cv2.INTER_LINEAR)

        # 4. Position onto RipVIS background frame
        bx1 = max(0, cx - dst_w // 2)
        by1 = max(0, cy - dst_h // 2)
        bx2 = min(bg_w, bx1 + dst_w)
        by2 = min(bg_h, by1 + dst_h)

        actual_w = bx2 - bx1
        actual_h = by2 - by1

        if actual_w <= 4 or actual_h <= 4:
            return bg_frame.copy(), (cx, cy, cx + 20, cy + 20)

        patch_rgb = downscaled_rgb[:actual_h, :actual_w]
        patch_alpha = downscaled_alpha[:actual_h, :actual_w, np.newaxis]
        bg_roi = bg_frame[by1:by2, bx1:bx2]

        # 5. Alpha blend with feathering
        blended_roi = (
            patch_rgb.astype(np.float32) * patch_alpha +
            bg_roi.astype(np.float32) * (1.0 - patch_alpha)
        ).astype(np.uint8)

        output_frame = bg_frame.copy()
        output_frame[by1:by2, bx1:bx2] = blended_roi

        # Swimmer core bounding box
        swimmer_w = max(16, int(target_height_px * 0.6))
        swimmer_h = max(16, target_height_px)
        swimmer_bbox = (
            max(0, cx - swimmer_w // 2),
            max(0, cy - swimmer_h // 2),
            min(bg_w, cx + swimmer_w // 2),
            min(bg_h, cy + swimmer_h // 2),
        )

        return output_frame, swimmer_bbox

    @staticmethod
    def create_panel_with_zoomed_inset(
        full_frame: np.ndarray,
        bbox: Tuple[int, int, int, int],
        sample_title: str = "Swimmer Zoom Inset",
    ) -> np.ndarray:
        """
        Creates a high-clarity inspection preview with a neon-green bounding box
        and a 320x320 4x Zoom Inset panel in the top-right corner.
        """
        preview = full_frame.copy()
        h, w = preview.shape[:2]
        x1, y1, x2, y2 = bbox

        cx = (x1 + x2) // 2
        cy = (y1 + y2) // 2

        # 1. Draw neon-green bounding box on the full image
        cv2.rectangle(preview, (x1, y1), (x2, y2), (0, 255, 128), 3)

        # 2. Extract 160x160 region around swimmer
        crop_radius = max(60, int(max(x2 - x1, y2 - y1) * 1.1))
        zx1 = max(0, cx - crop_radius)
        zy1 = max(0, cy - crop_radius)
        zx2 = min(w, cx + crop_radius)
        zy2 = min(h, cy + crop_radius)

        zoom_crop = full_frame[zy1:zy2, zx1:zx2]
        if zoom_crop.shape[0] > 10 and zoom_crop.shape[1] > 10:
            # 3. Resize to 320x320 with Lanczos for super-sharp magnification
            zoom_inset = cv2.resize(zoom_crop, (320, 320), interpolation=cv2.INTER_LANCZOS4)

            # Draw border and title bar
            cv2.rectangle(zoom_inset, (0, 0), (319, 319), (0, 255, 128), 4)
            cv2.putText(
                zoom_inset,
                sample_title,
                (12, 28),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (0, 255, 128),
                2,
                cv2.LINE_AA,
            )

            # 4. Overlay Zoom Inset in top-right corner
            inset_x = w - 340
            inset_y = 20
            if inset_x > 0 and inset_y + 320 < h:
                preview[inset_y : inset_y + 320, inset_x : inset_x + 320] = zoom_inset

        return preview
