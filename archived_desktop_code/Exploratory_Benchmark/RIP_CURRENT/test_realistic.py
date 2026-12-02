import cv2
import numpy as np
import math
from pathlib import Path

def test_realistic_synthesis():
    crop_path = "/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/mobdrone_swimmers/mob_crop_22_DJI_0804_0004_20m_1050.png"
    crop_bgr = cv2.imread(crop_path)
    
    bg_path = "/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/ripvis_backgrounds/video_106_frames_frame_0000.jpg"
    bg_bgr = cv2.imread(bg_path)
    
    print("Crop size:", crop_bgr.shape)
    print("Background size:", bg_bgr.shape)
    
    # 1. Scale calibration relative to background frame height
    bg_h, bg_w = bg_bgr.shape[:2]
    # For 20m altitude, human is ~7.5% of frame height
    target_h = int(bg_h * 0.075)  # e.g., ~80px in 1080p, ~160px in 4K
    aspect = crop_bgr.shape[1] / float(crop_bgr.shape[0])
    target_w = max(24, int(target_h * aspect))
    print(f"Calibrated swimmer dimensions: {target_w}x{target_h} px (GSD scale)")

    # 2. Extract clean, sharp swimmer matte from original crop
    crop_lab = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2LAB)
    # Border water color estimate
    pad_y = max(3, int(crop_bgr.shape[0] * 0.08))
    pad_x = max(3, int(crop_bgr.shape[1] * 0.08))
    border = np.concatenate([
        crop_lab[:pad_y, :].reshape(-1, 3),
        crop_lab[-pad_y:, :].reshape(-1, 3),
        crop_lab[:, :pad_x].reshape(-1, 3),
        crop_lab[:, -pad_x:].reshape(-1, 3),
    ], axis=0)
    bg_med = np.median(border, axis=0)
    bg_std = np.std(border, axis=0) + 1e-3
    color_dist = np.sqrt(np.sum(((crop_lab.astype(np.float32) - bg_med) / bg_std) ** 2, axis=2))
    
    # Human features
    r, g, b = crop_bgr[..., 2].astype(float), crop_bgr[..., 1].astype(float), crop_bgr[..., 0].astype(float)
    hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    sat, val = hsv[..., 1], hsv[..., 2]
    
    is_skin = (r > b + 3) & (r > g - 15) & (sat > 15) & (val > 30)
    is_suit_or_body = (color_dist > 1.45) | (val < 45)
    fg = is_skin | is_suit_or_body
    
    mask = fg.astype(np.uint8) * 255
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)
    
    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        largest = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
        mask = np.where(labels == largest, 255, 0).astype(np.uint8)
        
    # Distance transform for tight 1-pixel anti-aliased edge (preserves crisp silhouette)
    dist_in = cv2.distanceTransform(mask, cv2.DIST_L2, 3)
    dist_out = cv2.distanceTransform(255 - mask, cv2.DIST_L2, 3)
    alpha = np.clip((dist_in - dist_out + 1.0) / 2.0, 0.0, 1.0)
    
    # 3. High-Fidelity Downscaling with Edge Enhancement
    # Pre-sharpen the crop before resizing
    crop_sharp = cv2.addWeighted(crop_bgr, 1.35, cv2.GaussianBlur(crop_bgr, (0, 0), 1.0), -0.35, 0)
    swimmer_small = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
    alpha_small = cv2.resize(alpha, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
    alpha_small = np.clip(alpha_small, 0.0, 1.0)
    
    # 4. Realistic Placement in Open Ocean
    cx, cy = int(bg_w * 0.55), int(bg_h * 0.45)
    x1 = cx - target_w // 2
    y1 = cy - target_h // 2
    x2 = x1 + target_w
    y2 = y1 + target_h
    
    bg_patch = bg_bgr[y1:y2, x1:x2].astype(np.float32)
    swimmer_f = swimmer_small.astype(np.float32)
    
    # Color grading: match ambient luminance & water tint
    water_mean = np.mean(bg_patch, axis=(0, 1))
    
    # Physics submersion: top 35% is emergent (crisp skin, wet specular glint)
    # lower 65% is submerged with gentle Beer-Lambert depth extinction
    emergent_h = int(target_h * 0.35)
    for y in range(target_h):
        if y < emergent_h:
            # Emergent head/arms: slight specular contrast
            swimmer_f[y] = np.clip(swimmer_f[y] * 1.06, 0, 255)
        else:
            depth_ratio = (y - emergent_h) / float(target_h - emergent_h)
            # Gentle extinction (NOT completely washing out the human body)
            decay_r = math.exp(-0.75 * depth_ratio)
            decay_g = math.exp(-0.20 * depth_ratio)
            decay_b = math.exp(-0.08 * depth_ratio)
            
            swimmer_f[y, :, 2] = swimmer_f[y, :, 2] * decay_r + water_mean[2] * (1.0 - decay_r)
            swimmer_f[y, :, 1] = swimmer_f[y, :, 1] * decay_g + water_mean[1] * (1.0 - decay_g)
            swimmer_f[y, :, 0] = swimmer_f[y, :, 0] * decay_b + water_mean[0] * (1.0 - decay_b)
            
    # Surface Meniscus & Micro-Wake (Whitewater foam ring around emergent boundary)
    alpha_core = (alpha_small > 0.55).astype(np.uint8)
    dilated_rim = cv2.dilate(alpha_core, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    rim = cv2.bitwise_and(dilated_rim, cv2.bitwise_not(alpha_core))
    rim[emergent_h + 6:] = 0  # Only at surface boundary!
    
    foam_color = np.array([245, 252, 255], dtype=np.float32)
    foam_alpha = (rim.astype(np.float32) * 0.65)[:, :, None]
    
    # Composite
    alpha_3d = alpha_small[:, :, None]
    comp = swimmer_f * alpha_3d + bg_patch * (1.0 - alpha_3d)
    comp = comp * (1.0 - foam_alpha) + foam_color * foam_alpha
    
    result = bg_bgr.copy()
    result[y1:y2, x1:x2] = np.clip(comp, 0, 255).astype(np.uint8)
    
    # Inset zoom
    pad = int(target_h * 0.6)
    zx1 = max(0, x1 - pad)
    zy1 = max(0, y1 - pad)
    zx2 = min(bg_w, x2 + pad)
    zy2 = min(bg_h, y2 + pad)
    zoom_raw = result[zy1:zy2, zx1:zx2]
    
    # Sharp enlargement for preview
    zoom_sharp = cv2.resize(zoom_raw, (320, 320), interpolation=cv2.INTER_LANCZOS4)
    zoom_blur = cv2.GaussianBlur(zoom_sharp, (0, 0), 1.2)
    zoom_sharp = cv2.addWeighted(zoom_sharp, 1.4, zoom_blur, -0.4, 0)
    
    cv2.rectangle(result, (x1, y1), (x2, y2), (0, 255, 0), 2)
    cv2.putText(zoom_sharp, f"Realistic Submersion H={target_h}px", (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
    result[20:340, bg_w - 340:bg_w - 20] = zoom_sharp
    cv2.rectangle(result, (bg_w - 340, 20), (bg_w - 20, 340), (0, 255, 255), 2)
    
    out_path = "/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/test_realistic_output.jpg"
    cv2.imwrite(out_path, result)
    cv2.imwrite("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/test_realistic_zoom.jpg", zoom_sharp)
    print("SUCCESS: wrote test_realistic_output.jpg and test_realistic_zoom.jpg")

if __name__ == '__main__':
    test_realistic_synthesis()
