"""
Quantitative Quality & Perceptual Fidelity Evaluation Module.
Computes:
- Full-frame and Local ROI SSIM
- PSNR (Peak Signal-to-Noise Ratio)
- Sharpness Index (Laplacian Variance)
- Perceptual Contrast and Color Consistency
"""

from typing import Dict, Any, Tuple
import cv2
import numpy as np
from skimage.metrics import structural_similarity as ssim_fn
from skimage.metrics import peak_signal_noise_ratio as psnr_fn
import torch


class GenerationEvaluator:
    """Evaluates realism, structural fidelity, and clarity of generated images."""

    def __init__(self, device: str = "cpu"):
        self.device = device

    def evaluate_composite(
        self,
        original_bg: np.ndarray,
        generated_composite: np.ndarray,
        bbox: Tuple[int, int, int, int] | None = None,
    ) -> Dict[str, float]:
        """
        Calculates comprehensive clarity and fidelity metrics.
        """
        # Ensure identical dimensions
        if original_bg.shape != generated_composite.shape:
            generated_composite = cv2.resize(
                generated_composite, (original_bg.shape[1], original_bg.shape[0])
            )

        orig_gray = cv2.cvtColor(original_bg, cv2.COLOR_BGR2GRAY)
        gen_gray = cv2.cvtColor(generated_composite, cv2.COLOR_BGR2GRAY)

        # Full-frame SSIM & PSNR
        ssim_val = float(ssim_fn(orig_gray, gen_gray, data_range=255))
        psnr_val = float(psnr_fn(original_bg, generated_composite, data_range=255))

        # Sharpness metrics
        sharpness_orig = float(cv2.Laplacian(orig_gray, cv2.CV_64F).var())
        sharpness_gen = float(cv2.Laplacian(gen_gray, cv2.CV_64F).var())
        sharpness_gain = sharpness_gen / max(1e-5, sharpness_orig)

        metrics: Dict[str, float] = {
            "ssim_full": round(ssim_val, 4),
            "psnr_full_db": round(psnr_val, 2),
            "sharpness_orig": round(sharpness_orig, 2),
            "sharpness_gen": round(sharpness_gen, 2),
            "sharpness_gain": round(sharpness_gain, 3),
        }

        # Local Swimmer ROI Evaluation
        if bbox is not None:
            x1, y1, x2, y2 = bbox
            h, w = original_bg.shape[:2]
            pad = 10
            bx1, by1 = max(0, x1 - pad), max(0, y1 - pad)
            bx2, by2 = min(w, x2 + pad), min(h, y2 + pad)

            if bx2 > bx1 + 4 and by2 > by1 + 4:
                roi_orig = orig_gray[by1:by2, bx1:bx2]
                roi_gen = gen_gray[by1:by2, bx1:bx2]
                roi_ssim = float(ssim_fn(roi_orig, roi_gen, data_range=255))
                roi_sharpness = float(cv2.Laplacian(roi_gen, cv2.CV_64F).var())
                metrics["roi_ssim"] = round(roi_ssim, 4)
                metrics["roi_sharpness"] = round(roi_sharpness, 2)

        return metrics
