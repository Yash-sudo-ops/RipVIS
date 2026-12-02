"""
High-Clarity & Perceptual Super-Resolution / Texture Enhancement Module.

Engineered specifically to maximize image sharpness, edge definition,
and water micro-texture clarity in generated aerial rip-current imagery.
"""

from typing import Tuple
import cv2
import numpy as np
from config import config


class ClarityEnhancer:
    """Multi-Scale Image Clarity and Detail Enhancement Engine."""

    def __init__(
        self,
        sharpen_alpha: float = config.CLARITY_SHARPEN_ALPHA,
        contrast_adjust: float = config.CLARITY_CONTRAST_ADJUST,
    ):
        self.sharpen_alpha = sharpen_alpha
        self.contrast_adjust = contrast_adjust

    def enhance_image(self, image: np.ndarray, bbox: Tuple[int, int, int, int] | None = None) -> np.ndarray:
        """
        Enhance clarity across full frame and apply focused edge/texture enhancement on target object.
        """
        img = image.copy()

        # 1. Convert to LAB color space for luminance-preserving contrast enhancement
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        l_channel, a_channel, b_channel = cv2.split(lab)

        # CLAHE (Contrast Limited Adaptive Histogram Equalization) on L-channel
        clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
        l_enhanced = clahe.apply(l_channel)

        lab_merged = cv2.merge([l_enhanced, a_channel, b_channel])
        contrast_img = cv2.cvtColor(lab_merged, cv2.COLOR_LAB2BGR)

        # 2. Edge-preserving Unsharp Masking (high-frequency detail extraction)
        # Using bilateral filter to prevent noise amplification while keeping wave edges crisp
        smooth = cv2.bilateralFilter(contrast_img, d=5, sigmaColor=35, sigmaSpace=35)
        high_freq = cv2.subtract(contrast_img, smooth)
        
        sharp_img = cv2.addWeighted(
            contrast_img, 1.0, high_freq, float(self.sharpen_alpha), 0
        )

        # 3. Targeted high-resolution refinement on the swimmer bounding box region
        if bbox is not None:
            x1, y1, x2, y2 = bbox
            h, w = sharp_img.shape[:2]
            pad = 20
            bx1, by1 = max(0, x1 - pad), max(0, y1 - pad)
            bx2, by2 = min(w, x2 + pad), min(h, y2 + pad)

            if bx2 > bx1 and by2 > by1:
                roi = sharp_img[by1:by2, bx1:bx2]
                
                # Unsharp mask specifically on the swimmer ROI
                gaussian_roi = cv2.GaussianBlur(roi, (0, 0), 2.0)
                roi_sharp = cv2.addWeighted(roi, 1.4, gaussian_roi, -0.4, 0)
                
                # Smooth blend back to sharp_img
                sharp_img[by1:by2, bx1:bx2] = roi_sharp

        return sharp_img

    @staticmethod
    def measure_sharpness(image: np.ndarray) -> float:
        """Calculate image sharpness score using the variance of the Laplacian."""
        if len(image.shape) == 3:
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        else:
            gray = image
        return float(cv2.Laplacian(gray, cv2.CV_64F).var())
