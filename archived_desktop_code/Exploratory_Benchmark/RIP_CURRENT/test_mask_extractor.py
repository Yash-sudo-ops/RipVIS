import cv2
import numpy as np
from pathlib import Path

def get_clean_mask(crop_resized):
    h, w = crop_resized.shape[:2]
    lab = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2LAB)
    
    # Border sampling
    border = np.concatenate([
        lab[:3, :].reshape(-1, 3),
        lab[-3:, :].reshape(-1, 3),
        lab[:, :3].reshape(-1, 3),
        lab[:, -3:].reshape(-1, 3)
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
    
    # 1. Skin tones (arms, face, legs)
    is_skin = (r > b + 3) & (r > g - 4) & (val > 35)
    # 2. Wetsuit / dark trunks / dark hair
    is_wetsuit = (val < 48)
    # 3. Light swimsuit / rashguard
    is_bright = (r > 130) & (g > 130) & (b > 130) & (dist > 1.3)
    # 4. Swimmer body distinct from water
    is_distinct = (dist > 1.45)
    # Exclude bright splash bubbles if not body
    is_splash = (val > 145) & (sat < 35) & (~is_skin)
    
    fg = (is_skin | is_wetsuit | is_bright | is_distinct) & (~is_splash)
    mask = fg.astype(np.uint8) * 255
    
    # Elliptical weighting (exclude boundary ripples from source)
    y_g, x_g = np.mgrid[:h, :w]
    cy_m, cx_m = h / 2.0, w / 2.0
    ellip = ((x_g - cx_m)/(w * 0.46))**2 + ((y_g - cy_m)/(h * 0.46))**2 <= 1.0
    mask = cv2.bitwise_and(mask, (ellip.astype(np.uint8) * 255))
    
    # Clean morphology: fill internal holes, keep solid body
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    
    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        keep = np.zeros_like(mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.12:
                keep[labels == i] = 255
        mask = keep
        
    return mask

print("Mask extractor loaded successfully")
