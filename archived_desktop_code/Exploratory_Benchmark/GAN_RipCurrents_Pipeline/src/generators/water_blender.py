"""
Realistic Water Harmonizer and Resolution-Fix Compositing Engine.
Imprints real SeaDronesSee swimmer/kayak crops into RipVIS beach ocean scenes.
"""

from typing import Tuple, Dict, Any, Optional
import os
import random
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter


class WaterHarmonizerEngine:
    """Implements 4-region mask decomposition, border-water statistical matching, and resolution-fix compositing."""

    def __init__(
        self,
        working_canvas_px: int = 1024,
        large_render_px: int = 300,
        ring_dilation: float = 0.45,
    ):
        self.working_canvas_px = working_canvas_px
        self.large_render_px = large_render_px
        self.ring_dilation = ring_dilation

    def build_4region_mask(
        self,
        canvas_size: int,
        cx: float,
        cy: float,
        body_px: float,
        sun_deg: float = 45.0,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """
        Builds 4-region hydrodynamic mask:
        1. Body (core subject ellipse)
        2. Smear (underwater depth refraction trail)
        3. Ring (turbulent wake and water disturbance perimeter)
        4. Shadow (projected sun shadow)
        """
        w = h = canvas_size
        body_w, body_h = body_px * 0.55, body_px

        # 1. Body
        body = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(body)
        d.ellipse(
            [cx - body_w / 2, cy - body_h / 2, cx + body_w / 2, cy + body_h / 2],
            fill=255,
        )
        body_np = np.array(body) > 0

        # 2. Submerged Smear
        smear = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(smear)
        smear_h = body_h * 1.5
        d.ellipse(
            [cx - body_w / 2, cy, cx + body_w / 2, cy + smear_h],
            fill=255,
        )
        smear_np = np.array(smear.filter(ImageFilter.GaussianBlur(6))) > 40
        smear_np = smear_np & ~body_np

        # 3. Wake Ring
        ring_pad = body_w * self.ring_dilation
        ring_outer = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(ring_outer)
        d.ellipse(
            [
                cx - body_w / 2 - ring_pad,
                cy - body_h / 2 - ring_pad,
                cx + body_w / 2 + ring_pad,
                cy + body_h / 2 + ring_pad,
            ],
            fill=255,
        )
        ring_np = (np.array(ring_outer) > 0) & ~body_np & ~smear_np

        # 4. Shadow
        sun_rad = np.deg2rad(sun_deg)
        shadow_offset = body_h * 0.8
        scx = cx + shadow_offset * np.cos(sun_rad)
        scy = cy + shadow_offset * np.sin(sun_rad)
        shadow = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(shadow)
        d.ellipse(
            [scx - body_w / 2, scy - body_h * 0.15, scx + body_w / 2, scy + body_h * 0.15],
            fill=255,
        )
        shadow_np = np.array(shadow) > 0

        return body_np, smear_np, ring_np, shadow_np

    @staticmethod
    def match_color_and_blend(
        crop_canvas_rgb: np.ndarray,
        bg_canvas_rgb: np.ndarray,
        union_mask_bool: np.ndarray,
        feather_radius: int = 16,
    ) -> np.ndarray:
        """
        Matches statistical mean and standard deviation of surrounding RipVIS background water
        and blends using Gaussian alpha feathering.
        """
        inp_np = crop_canvas_rgb.astype(np.float32)
        bg_np = bg_canvas_rgb.astype(np.float32)

        # 1. Sample surrounding RipVIS water using border dilation
        border_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31))
        dilated_mask = cv2.dilate(union_mask_bool.astype(np.uint8), border_kernel) > 0
        surround_water = dilated_mask & (~union_mask_bool)

        if np.any(surround_water) and np.any(union_mask_bool):
            bg_mean = bg_np[surround_water].mean(axis=0)
            bg_std = bg_np[surround_water].std(axis=0) + 1e-5
            inp_mean = inp_np[union_mask_bool].mean(axis=0)
            inp_std = inp_np[union_mask_bool].std(axis=0) + 1e-5

            # Transform crop water tone to match surrounding RipVIS ocean water
            inp_matched = (inp_np - inp_mean) * (bg_std / inp_std) + bg_mean
            inp_np = np.clip(inp_matched, 0, 255)

        # 2. Gaussian Alpha Feathering
        mask_u8 = (union_mask_bool * 255).astype(np.uint8)
        mask_pil = Image.fromarray(mask_u8)
        feathered_mask = mask_pil.filter(ImageFilter.GaussianBlur(feather_radius))
        alpha = np.array(feathered_mask).astype(np.float32) / 255.0

        if alpha.ndim == 2:
            alpha = alpha[:, :, np.newaxis]

        blended = inp_np * alpha + bg_np * (1.0 - alpha)
        return np.clip(blended, 0, 255).astype(np.uint8)

    @staticmethod
    def add_capture_noise(img_rgb: np.ndarray) -> np.ndarray:
        """Adds subtle drone sensor grain."""
        arr = img_rgb.astype(np.float32)
        noise = np.random.normal(0, 2.0, arr.shape)
        return np.clip(arr + noise, 0, 255).astype(np.uint8)

    def composite_swimmer_sample(
        self,
        bg_pil: Image.Image,
        crop_pil: Image.Image,
        px: int,
        py: int,
        target_px: float = 55.0,
        sun_deg: float = 45.0,
    ) -> Tuple[np.ndarray, np.ndarray, Tuple[int, int, int, int]]:
        """
        Executes both Direct Small and Resolution-Fix (300px -> target_px) compositing.
        Returns:
            clean_full_frame (np.ndarray): Full RipVIS image with resolution-fix swimmer
            side_by_side_preview (np.ndarray): Comparison panel (Direct Small vs Resolution Fix)
            bbox (Tuple[int, int, int, int]): Target bounding box on full frame
        """
        bw, bh = bg_pil.size
        half = self.working_canvas_px // 2

        # 1. Extract 1024x1024 working canvas centered around (px, py)
        left = int(max(0, min(bw - self.working_canvas_px, px - half)))
        top = int(max(0, min(bh - self.working_canvas_px, py - half)))
        canvas_pil = bg_pil.crop((left, top, left + self.working_canvas_px, top + self.working_canvas_px))
        cx, cy = px - left, py - top

        canvas_rgb = np.array(canvas_pil.convert("RGB"))

        # -------------------------------------------------------------
        # Step A: 300px High-Resolution Render
        # -------------------------------------------------------------
        body_300, smear_300, ring_300, shadow_300 = self.build_4region_mask(
            self.working_canvas_px, cx, cy, self.large_render_px, sun_deg
        )
        union_300 = body_300 | smear_300 | ring_300 | shadow_300

        # Scale SeaDronesSee crop into canvas at 300px
        cw, ch = crop_pil.size
        aspect = cw / max(1, ch)
        cw_300 = max(40, int(self.large_render_px * 0.7 * aspect))
        ch_300 = max(40, int(self.large_render_px * 0.9))

        crop_resized_300 = crop_pil.resize((cw_300, ch_300), Image.LANCZOS)
        crop_canvas_300 = canvas_pil.copy()
        crop_canvas_300.paste(crop_resized_300, (int(cx - cw_300 // 2), int(cy - ch_300 // 2)))
        crop_canvas_300_rgb = np.array(crop_canvas_300.convert("RGB"))

        # Blend 300px render with border water statistical matching
        large_blended = self.match_color_and_blend(
            crop_canvas_300_rgb, canvas_rgb, union_300, feather_radius=16
        )

        # -------------------------------------------------------------
        # Step B: Resolution Fix Downscaling (300px -> target_px)
        # -------------------------------------------------------------
        crop_box_300 = (
            int(cx - self.large_render_px // 2),
            int(cy - self.large_render_px // 2),
            int(cx + self.large_render_px // 2),
            int(cy + self.large_render_px // 2),
        )
        large_pil = Image.fromarray(large_blended)
        swimmer_crop_300 = large_pil.crop(crop_box_300)

        # Downscale 300px crop to target size with Lanczos
        downscaled_patch_pil = swimmer_crop_300.resize(
            (int(target_px * 1.2), int(target_px * 1.2)), Image.LANCZOS
        )
        downscaled_patch_rgb = self.add_capture_noise(np.array(downscaled_patch_pil))

        # Composite downscaled patch back onto full RipVIS canvas
        res_canvas_pil = canvas_pil.copy()
        pw, ph = downscaled_patch_pil.size
        res_canvas_pil.paste(Image.fromarray(downscaled_patch_rgb), (int(cx - pw // 2), int(cy - ph // 2)))
        res_canvas_rgb = np.array(res_canvas_pil.convert("RGB"))

        # Paste canvas back into full RipVIS background frame
        full_result_pil = bg_pil.copy()
        full_result_pil.paste(res_canvas_pil, (left, top))
        clean_full_frame = np.array(full_result_pil.convert("RGB"))

        # -------------------------------------------------------------
        # Step C: Direct Small Render (for Side-by-Side Comparison)
        # -------------------------------------------------------------
        body_s, smear_s, ring_s, shadow_s = self.build_4region_mask(
            self.working_canvas_px, cx, cy, target_px, sun_deg
        )
        union_s = body_s | smear_s | ring_s | shadow_s

        cw_s = max(16, int(target_px * 0.7 * aspect))
        ch_s = max(16, int(target_px * 0.9))
        crop_resized_s = crop_pil.resize((cw_s, ch_s), Image.LANCZOS)
        crop_canvas_s = canvas_pil.copy()
        crop_canvas_s.paste(crop_resized_s, (int(cx - cw_s // 2), int(cy - ch_s // 2)))
        crop_canvas_s_rgb = np.array(crop_canvas_s.convert("RGB"))

        direct_small_blended = self.match_color_and_blend(
            crop_canvas_s_rgb, canvas_rgb, union_s, feather_radius=8
        )

        direct_small_full = bg_pil.copy()
        direct_small_full.paste(Image.fromarray(direct_small_blended), (left, top))
        direct_small_full_rgb = np.array(direct_small_full.convert("RGB"))

        # -------------------------------------------------------------
        # Step D: Build Side-by-Side Comparison Panel (Matching Reference Images)
        # -------------------------------------------------------------
        fw, fh = bw, bh
        side_by_side = Image.new("RGB", (fw * 2 + 10, fh), (20, 20, 20))
        side_by_side.paste(Image.fromarray(direct_small_full_rgb), (0, 0))
        side_by_side.paste(Image.fromarray(clean_full_frame), (fw + 10, 0))

        draw = ImageDraw.Draw(side_by_side)
        draw.text((15, 15), f"Direct Small ({int(target_px)}px)", fill=(255, 255, 255))
        draw.text((fw + 25, 15), f"Resolution Fix (300px -> {int(target_px)}px)", fill=(255, 255, 255))

        side_by_side_preview = np.array(side_by_side)

        # Swimmer bounding box on full frame
        half_box = int(target_px * 0.6)
        bbox = (
            max(0, px - half_box),
            max(0, py - half_box),
            min(bw, px + half_box),
            min(bh, py + half_box),
        )

        return clean_full_frame, side_by_side_preview, bbox
