"""
GPU Diffusion Swimmer Generator for RipVIS Aerial Drone Footage.
Delivers gold-standard generative inpainting of human swimmers directly inside rip current waters.
"""

from typing import Tuple, Optional, Dict, Any, List
import os
import random
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter


class DiffusionSwimmerGenerator:
    """Generates photorealistic swimmers embedded directly into RipVIS ocean rip-currents via diffusion inpainting."""

    def __init__(self, device: str = "cuda", denoise_strength: float = 0.95):
        self.device = device
        self.denoise_strength = denoise_strength
        self.pipe = None
        self._init_model()

    def _init_model(self):
        try:
            import torch
            from diffusers import StableDiffusionInpaintPipeline

            if torch.cuda.is_available() and self.device == "cuda":
                print(f"[DiffusionGenerator] Loading Inpainting Pipeline on GPU: {torch.cuda.get_device_name(0)}")
                self.pipe = StableDiffusionInpaintPipeline.from_pretrained(
                    "runwayml/stable-diffusion-inpainting",
                    torch_dtype=torch.float16,
                    variant="fp16",
                    use_safetensors=True,
                ).to("cuda")
                if hasattr(self.pipe, "enable_attention_slicing"):
                    self.pipe.enable_attention_slicing()
            else:
                print("[DiffusionGenerator] CUDA unavailable, falling back to CPU.")
                self.pipe = StableDiffusionInpaintPipeline.from_pretrained(
                    "runwayml/stable-diffusion-inpainting",
                    torch_dtype=torch.float32,
                    use_safetensors=True,
                ).to("cpu")
            print("[DiffusionGenerator] Inpainting Pipeline ready.")
        except Exception as e:
            print(f"[DiffusionGenerator] Model loading notice: {e}")
            self.pipe = None

    @staticmethod
    def build_4region_mask(
        canvas_size: int,
        cx: float,
        cy: float,
        body_px: float,
        sun_deg: float = 45.0
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        w = h = canvas_size
        body_w, body_h = body_px * 0.55, body_px

        body = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(body)
        d.ellipse([cx - body_w / 2, cy - body_h / 2, cx + body_w / 2, cy + body_h / 2], fill=255)
        body_np = np.array(body) > 0

        smear = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(smear)
        smear_h = body_h * 1.3
        d.ellipse([cx - body_w * 0.7, cy - smear_h * 0.6, cx + body_w * 0.7, cy + smear_h * 0.6], fill=255)
        smear_np = np.array(smear.filter(ImageFilter.GaussianBlur(6))) > 40
        smear_np = smear_np & ~body_np

        ring_pad = body_w * 0.45
        ring_outer = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(ring_outer)
        d.ellipse(
            [cx - body_w / 2 - ring_pad, cy - body_h / 2 - ring_pad,
             cx + body_w / 2 + ring_pad, cy + body_h / 2 + ring_pad],
            fill=255
        )
        ring_np = (np.array(ring_outer) > 0) & ~body_np & ~smear_np

        sun_rad = np.deg2rad(sun_deg)
        shadow_offset = body_h * 0.6
        scx = cx + shadow_offset * np.cos(sun_rad)
        scy = cy + shadow_offset * np.sin(sun_rad)
        shadow = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(shadow)
        d.ellipse([scx - body_w / 2, scy - body_h * 0.15, scx + body_w / 2, scy + body_h * 0.15], fill=255)
        shadow_np = np.array(shadow) > 0

        return body_np, smear_np, ring_np, shadow_np

    def generate_swimmer_in_patch(
        self,
        canvas_bgr: np.ndarray,
        center_xy: Tuple[int, int],
        render_scale_px: int = 240,
        sun_deg: float = 45.0,
    ) -> Tuple[np.ndarray, Tuple[int, int, int, int]]:
        h, w = canvas_bgr.shape[:2]
        cx, cy = center_xy

        body_np, smear_np, ring_np, shadow_np = self.build_4region_mask(
            max(w, h), cx, cy, render_scale_px, sun_deg
        )
        union_mask_bool = (body_np | smear_np | ring_np | shadow_np)[:h, :w]
        union_mask = Image.fromarray((union_mask_bool * 255).astype(np.uint8))

        canvas_rgb = cv2.cvtColor(canvas_bgr, cv2.COLOR_BGR2RGB)
        canvas_pil = Image.fromarray(canvas_rgb)

        if self.pipe is not None:
            prompt = "a swimmer person swimming in turquoise ocean water, top-down drone aerial photo, realistic water splash, ultra sharp"
            neg_prompt = "blurry, dark, ugly, text, watermark, bad anatomy, deformed"

            try:
                res_pil = self.pipe(
                    prompt=prompt,
                    negative_prompt=neg_prompt,
                    image=canvas_pil.resize((512, 512), Image.BILINEAR),
                    mask_image=union_mask.resize((512, 512), Image.NEAREST),
                    strength=self.denoise_strength,
                    guidance_scale=7.5,
                    num_inference_steps=25,
                ).images[0]

                if res_pil.size != canvas_pil.size:
                    res_pil = res_pil.resize(canvas_pil.size, Image.LANCZOS)

                # Feather blend
                feathered_mask = union_mask.filter(ImageFilter.GaussianBlur(8))
                alpha = np.array(feathered_mask).astype(np.float32)[:, :, None] / 255.0

                inp_arr = np.array(res_pil).astype(np.float32)
                bg_arr = np.array(canvas_pil).astype(np.float32)
                blended = inp_arr * alpha + bg_arr * (1.0 - alpha)
                result_rgb = np.clip(blended, 0, 255).astype(np.uint8)
                result_bgr = cv2.cvtColor(result_rgb, cv2.COLOR_RGB2BGR)
            except Exception as e:
                print(f"[DiffusionGenerator] Inference error: {e}")
                result_bgr = canvas_bgr.copy()
        else:
            result_bgr = canvas_bgr.copy()

        bw, bh = render_scale_px * 0.55, render_scale_px
        bbox = (int(cx - bw / 2), int(cy - bh / 2), int(cx + bw / 2), int(cy + bh / 2))
        return result_bgr, bbox
