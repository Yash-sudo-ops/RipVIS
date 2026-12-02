"""
Generative SDXL Inpainting Engine with IP-Adapter Conditioning & Resolution Fix.

Replicates the exact architecture from Yash Dhameliya's pipeline:
- SDXL Inpainting Pipeline (diffusers/stable-diffusion-xl-1.0-inpainting-0.1)
- IP-Adapter Visual Crop Conditioning (h94/IP-Adapter)
- 4-Region Hydrodynamic Mask Decomposition (Body, Smear, Wake Ring, Sun Shadow)
- Border-Water Statistical Color Harmonization & Feathered Gaussian Blending
- High-Clarity 1024x1024 Side-by-Side Comparison Panels Matching Reference Images
"""

from typing import Tuple, Dict, Any, Optional
import os
import gc
import random
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageEnhance
import torch

os.environ["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"

try:
    from diffusers import StableDiffusionXLInpaintPipeline
    HAS_DIFFUSERS = True
except ImportError:
    HAS_DIFFUSERS = False

from config import config


class GenerativeInpaintEngine:
    """Generative SDXL Inpainting with IP-Adapter and Resolution Fix."""

    def __init__(
        self,
        device: str = config.DEVICE,
        working_canvas_px: int = 1024,
        large_render_px: int = 300,
        ring_dilation: float = 0.45,
    ):
        self.device = device
        self.working_canvas_px = working_canvas_px
        self.large_render_px = large_render_px
        self.ring_dilation = ring_dilation
        self.pipe = None
        self._load_pipeline()

    def _load_pipeline(self):
        """Loads SDXL Inpainting Pipeline with IP-Adapter using memory-safe offloading."""
        if not HAS_DIFFUSERS:
            print("[GenerativeInpaintEngine] diffusers library not found.")
            return

        print("=" * 60)
        print("[GenerativeInpaintEngine] Initializing SDXL Inpainting + IP-Adapter...")
        print("=" * 60)

        try:
            is_cuda = torch.cuda.is_available() and self.device != "cpu"
            dtype = torch.float16 if is_cuda else torch.float32

            print("[INFO] Loading StableDiffusionXLInpaintPipeline...")
            self.pipe = StableDiffusionXLInpaintPipeline.from_pretrained(
                "diffusers/stable-diffusion-xl-1.0-inpainting-0.1",
                torch_dtype=dtype,
                use_safetensors=True,
            )

            print("[INFO] Loading IP-Adapter visual conditioning weights...")
            self.pipe.load_ip_adapter(
                "h94/IP-Adapter",
                subfolder="sdxl_models",
                weight_name="ip-adapter_sdxl.safetensors",
            )
            self.pipe.set_ip_adapter_scale(0.85)

            if is_cuda:
                self.pipe.enable_model_cpu_offload()
                self.pipe.vae.enable_slicing()
                self.pipe.vae.enable_tiling()

            print("[OK] Generative Inpainting Pipeline loaded successfully!")
            print("=" * 60)
        except Exception as exc:
            print(f"[CRITICAL ERROR] Failed to load SDXL inpainting pipeline: {exc}")
            self.pipe = None

    def build_4region_mask(
        self,
        canvas_size: int,
        cx: float,
        cy: float,
        body_px: float,
        sun_deg: float = 45.0,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """
        Builds the 4-region hydrodynamic mask decomposition:
        - Body: core ellipse
        - Smear: underwater depth smear
        - Ring: surface foam/wake ring
        - Shadow: sun angle shadow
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
        smear_h = body_h * 1.4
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

        # 4. Sun Shadow
        sun_rad = np.deg2rad(sun_deg)
        shadow_offset = body_h * 0.75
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
        inpainted_pil: Image.Image,
        bg_canvas_pil: Image.Image,
        union_mask_bool: np.ndarray,
        feather_radius: int = 16,
    ) -> Image.Image:
        """
        Seamlessly harmonizes inpainted patch into RipVIS background canvas:
        1. Matches color mean & std of inpainted ocean water to surrounding background water.
        2. Applies smooth Gaussian alpha feathering so no mask edge is visible.
        """
        inp_np = np.array(inpainted_pil).astype(np.float32)
        bg_np = np.array(bg_canvas_pil).astype(np.float32)

        border_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31))
        dilated_mask = cv2.dilate(union_mask_bool.astype(np.uint8), border_kernel) > 0
        surround_water = dilated_mask & (~union_mask_bool)

        if np.any(surround_water) and np.any(union_mask_bool):
            bg_mean = bg_np[surround_water].mean(axis=0)
            bg_std = bg_np[surround_water].std(axis=0) + 1e-5
            inp_mean = inp_np[union_mask_bool].mean(axis=0)
            inp_std = inp_np[union_mask_bool].std(axis=0) + 1e-5

            inp_matched = (inp_np - inp_mean) * (bg_std / inp_std) + bg_mean
            inp_np = np.clip(inp_matched, 0, 255)

        mask_pil = Image.fromarray((union_mask_bool * 255).astype(np.uint8))
        feathered_mask = mask_pil.filter(ImageFilter.GaussianBlur(feather_radius))
        alpha = np.array(feathered_mask).astype(np.float32) / 255.0

        if alpha.ndim == 2:
            alpha = alpha[:, :, np.newaxis]

        blended = inp_np * alpha + bg_np * (1.0 - alpha)
        return Image.fromarray(np.clip(blended, 0, 255).astype(np.uint8))

    def inpaint_patch(
        self,
        canvas_img: Image.Image,
        mask_img: Image.Image,
        reference_crop: Image.Image,
        num_inference_steps: int = 28,
        guidance_scale: float = 6.5,
        strength: float = 0.97,
    ) -> Optional[Image.Image]:
        """Runs generative inpainting using IP-Adapter visual conditioning + photorealistic prompt."""
        if self.pipe is None:
            return None

        prompt = "high quality aerial drone photograph of a human swimmer person swimming in ocean water, clear anatomical head and arms, vivid swimwear, natural ocean water splashes, white wake foam, sunlight ocean reflection"
        negative_prompt = "blurry, low quality, dark blob, distorted anatomy, text, watermark, bad limbs, cartoon, illustration, oversaturated, gray fog"

        try:
            res = self.pipe(
                prompt=prompt,
                negative_prompt=negative_prompt,
                image=canvas_img,
                mask_image=mask_img,
                ip_adapter_image=reference_crop,
                strength=strength,
                guidance_scale=guidance_scale,
                num_inference_steps=num_inference_steps,
            ).images[0]
            return res
        except Exception as exc:
            print(f"[Inpaint Error] {exc}", flush=True)
            return None
        finally:
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

    def generate_sample(
        self,
        bg_pil: Image.Image,
        crop_pil: Image.Image,
        px: int,
        py: int,
        target_px: float = 65.0,
        sun_deg: float = 45.0,
    ) -> Tuple[Optional[Image.Image], Optional[Image.Image], Tuple[int, int, int, int]]:
        """
        Executes full generation:
        1. 300px High-Resolution Inpaint (Resolution Fix)
        2. Direct Small Inpaint (fills water on small scale)
        3. Side-by-side comparison image on 1024x1024 canvas matching Yash Dhameliya's Reference Images
        """
        bw, bh = bg_pil.size
        half = self.working_canvas_px // 2

        left = int(max(0, min(bw - self.working_canvas_px, px - half)))
        top = int(max(0, min(bh - self.working_canvas_px, py - half)))
        canvas = bg_pil.crop((left, top, left + self.working_canvas_px, top + self.working_canvas_px))
        cx, cy = px - left, py - top

        # -------------------------------------------------------------
        # 1. 300px High-Resolution Inpaint (Resolution Fix)
        # -------------------------------------------------------------
        body_300, smear_300, ring_300, shadow_300 = self.build_4region_mask(
            self.working_canvas_px, cx, cy, self.large_render_px, sun_deg
        )
        union_300_bool = body_300 | smear_300 | ring_300 | shadow_300
        union_300_img = Image.fromarray((union_300_bool * 255).astype(np.uint8))

        print(f"      -> Generating 300px SDXL Inpaint (Resolution Fix)...", flush=True)
        large_raw = self.inpaint_patch(canvas, union_300_img, crop_pil)
        if large_raw is not None:
            large_blended = self.match_color_and_blend(large_raw, canvas, union_300_bool, feather_radius=16)

            # Full clean training frame (composited onto full RipVIS image)
            full_clean_image = bg_pil.copy()
            full_clean_image.paste(large_blended, (left, top))
        else:
            large_blended = None
            full_clean_image = None

        # -------------------------------------------------------------
        # 2. Direct Small Inpaint (At target_px, e.g. 55px)
        # -------------------------------------------------------------
        body_s, smear_s, ring_s, shadow_s = self.build_4region_mask(
            self.working_canvas_px, cx, cy, target_px, sun_deg
        )
        union_s_bool = body_s | smear_s | ring_s | shadow_s
        union_s_img = Image.fromarray((union_s_bool * 255).astype(np.uint8))

        print(f"      -> Generating Direct Small SDXL Inpaint...", flush=True)
        direct_small_raw = self.inpaint_patch(canvas, union_s_img, crop_pil)
        if direct_small_raw is not None:
            direct_small_blended = self.match_color_and_blend(direct_small_raw, canvas, union_s_bool, feather_radius=8)
        else:
            direct_small_blended = None

        # -------------------------------------------------------------
        # 3. Side-by-Side Comparison Panel (Matching Reference Images)
        # -------------------------------------------------------------
        if large_blended is not None and direct_small_blended is not None:
            cw, ch = self.working_canvas_px, self.working_canvas_px
            side_by_side = Image.new("RGB", (cw * 2 + 20, ch), (25, 25, 25))
            side_by_side.paste(direct_small_blended, (0, 0))
            side_by_side.paste(large_blended, (cw + 20, 0))

            draw = ImageDraw.Draw(side_by_side)
            draw.text((25, 20), f"Direct Small ({int(target_px)}px)", fill=(255, 255, 255))
            draw.text((cw + 45, 20), f"Resolution Fix ({self.large_render_px}px -> {int(target_px)}px)", fill=(255, 255, 255))
        else:
            side_by_side = None

        # Clean memory
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

        # Bounding box
        half_box = int(self.large_render_px * 0.5)
        bbox = (
            max(0, px - half_box),
            max(0, py - half_box),
            min(bw, px + half_box),
            min(bh, py + half_box),
        )

        return full_clean_image, side_by_side, bbox
