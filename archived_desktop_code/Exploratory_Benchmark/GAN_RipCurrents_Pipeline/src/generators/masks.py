"""
Multi-Region Semantic Mask Decomposition & High-Precision Swimmer Segmentation.
"""

from typing import Tuple, Dict
import cv2
import numpy as np


class MaskDecomposer:
    """High-precision human swimmer segmentation and multi-region mask decomposition."""

    @staticmethod
    def extract_body_mask(crop_img: np.ndarray) -> np.ndarray:
        """
        Extracts human swimmer silhouette (head, arms, torso, swimwear, legs)
        from aerial drone crops with water background.
        """
        h, w = crop_img.shape[:2]

        # Convert to HSV and LAB
        hsv = cv2.cvtColor(crop_img, cv2.COLOR_BGR2HSV)
        lab = cv2.cvtColor(crop_img, cv2.COLOR_BGR2LAB)

        h_ch, s_ch, v_ch = cv2.split(hsv)
        l_ch, a_ch, b_ch = cv2.split(lab)

        # 1. Skin & Body Color Detection (Warm tones: Red/Orange/Yellow skin tones have higher 'a' and 'b' in LAB)
        skin_mask = (
            ((h_ch >= 0) & (h_ch <= 30) & (s_ch >= 25)) |
            ((h_ch >= 165) & (h_ch <= 180) & (s_ch >= 25)) |
            ((a_ch > 132) | (b_ch > 132))
        )

        # 2. Dark Swimwear / Wetsuit Detection (Low luminance in center region)
        dark_mask = (v_ch < 60) | (l_ch < 50)

        # 3. Bright / White Swimwear or Foam highlight
        bright_mask = (v_ch > 210) & (s_ch < 60)

        # Combine foreground cues
        fg_cues = (skin_mask | dark_mask | bright_mask).astype(np.uint8) * 255

        # Restrict to central ellipse of crop (where swimmer is centered)
        center_mask = np.zeros((h, w), dtype=np.uint8)
        cv2.ellipse(center_mask, (w // 2, h // 2), (int(w * 0.42), int(h * 0.42)), 0, 0, 360, 255, -1)
        initial_mask = cv2.bitwise_and(fg_cues, center_mask)

        # Morphological close and dilate to connect limbs and torso
        kernel_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        cleaned = cv2.morphologyEx(initial_mask, cv2.MORPH_CLOSE, kernel_close)

        # If too few foreground pixels, fallback to center weighted mask
        if cv2.countNonZero(cleaned) < (h * w * 0.03):
            cv2.ellipse(cleaned, (w // 2, h // 2), (int(w * 0.28), int(h * 0.38)), 0, 0, 360, 255, -1)

        # Keep the largest connected components in the center
        num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(cleaned)
        final_mask = np.zeros((h, w), dtype=np.uint8)
        for i in range(1, num_labels):
            area = stats[i, cv2.CC_STAT_AREA]
            cx, cy = centroids[i]
            # Check proximity to center
            dist_to_center = np.sqrt((cx - w / 2) ** 2 + (cy - h / 2) ** 2)
            if area > 100 and dist_to_center < (max(w, h) * 0.45):
                final_mask[labels == i] = 255

        if cv2.countNonZero(final_mask) == 0:
            cv2.ellipse(final_mask, (w // 2, h // 2), (int(w * 0.25), int(h * 0.35)), 0, 0, 360, 255, -1)

        # Smooth mask boundaries
        final_mask = cv2.GaussianBlur(final_mask, (5, 5), 0)
        return final_mask
