import cv2
import numpy as np

def reinhard_color_transfer(source_bgr, target_bgr):
    s_lab = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    t_lab = cv2.cvtColor(target_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    s_mean, s_std = np.mean(s_lab, axis=(0, 1)), np.std(s_lab, axis=(0, 1)) + 1e-4
    t_mean, t_std = np.mean(t_lab, axis=(0, 1)), np.std(t_lab, axis=(0, 1)) + 1e-4
    res_lab = (s_lab - s_mean) * (t_std / s_std) + t_mean
    res_lab = np.clip(res_lab, 0, 255).astype(np.uint8)
    return cv2.cvtColor(res_lab, cv2.COLOR_LAB2BGR)

def test_approach_b_fix():
    crop = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/mobdrone_swimmers/mob_crop_97_DJI_0915_0031_20m_1290.png")
    bg = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/ripvis_backgrounds/video_19_frames_frame_0000.jpg")
    bg_h, bg_w = bg.shape[:2]
    
    target_h = int(bg_h * 0.075)
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))
    
    # 1. Pre-sharpen swimmer
    blur = cv2.GaussianBlur(crop, (0, 0), 1.0)
    crop_sharp = cv2.addWeighted(crop, 1.30, blur, -0.30, 0)
    swimmer_small = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
    
    cx, cy = int(bg_w * 0.45), int(bg_h * 0.45)
    pad = int(target_h * 1.5)
    x1 = cx - pad
    y1 = cy - pad
    x2 = cx + pad
    y2 = cy + pad
    bg_patch = bg[y1:y2, x1:x2].copy()
    pw, ph = x2 - x1, y2 - y1
    
    px = (pw - target_w) // 2
    py = (ph - target_h) // 2
    
    # Swimmer mask
    crop_lab = cv2.cvtColor(swimmer_small, cv2.COLOR_BGR2LAB)
    border = np.concatenate([crop_lab[:3, :].reshape(-1,3), crop_lab[-3:, :].reshape(-1,3), crop_lab[:, :3].reshape(-1,3), crop_lab[:, -3:].reshape(-1,3)], axis=0)
    bg_med = np.median(border, axis=0)
    bg_std = np.std(border, axis=0) + 1e-3
    dist = np.sqrt(np.sum(((crop_lab.astype(np.float32) - bg_med) / bg_std) ** 2, axis=2))
    r, b = swimmer_small[..., 2].astype(float), swimmer_small[..., 0].astype(float)
    val = cv2.cvtColor(swimmer_small, cv2.COLOR_BGR2HSV)[..., 2]
    fg = (dist > 1.35) | (val < 50) | (r > b + 4)
    mask = fg.astype(np.uint8) * 255
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)
    
    # Distance transform
    dist_in = cv2.distanceTransform(mask, cv2.DIST_L2, 3)
    dist_out = cv2.distanceTransform(255 - mask, cv2.DIST_L2, 3)
    alpha = np.clip((dist_in - dist_out + 1.0) / 2.0, 0.0, 1.0)[:, :, None]
    
    # Wake mask
    full_mask = np.zeros((ph, pw), dtype=np.uint8)
    full_mask[py:py+target_h, px:px+target_w] = mask
    dilated = cv2.dilate(full_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (19, 19)))
    wake_mask = cv2.bitwise_and(dilated, cv2.bitwise_not(full_mask))
    
    # Simulated wake with color transfer + seamless clone
    noise = np.random.normal(20, 8, (ph, pw, 3)).astype(np.float32)
    wake_synth = np.clip(bg_patch.astype(np.float32) + noise, 0, 255).astype(np.uint8)
    wake_matched = reinhard_color_transfer(wake_synth, bg_patch)
    
    wake_mask_blur = cv2.GaussianBlur(wake_mask, (9, 9), 2.0)
    harmonized = cv2.seamlessClone(wake_matched, bg_patch, wake_mask_blur, (pw // 2, ph // 2), cv2.NORMAL_CLONE)
    
    # Place swimmer core
    harmonized_sub = harmonized[py:py+target_h, px:px+target_w].astype(np.float32)
    swimmer_f = swimmer_small.astype(np.float32)
    harmonized[py:py+target_h, px:px+target_w] = (swimmer_f * alpha + harmonized_sub * (1.0 - alpha)).astype(np.uint8)
    
    res = bg.copy()
    res[y1:y2, x1:x2] = harmonized
    
    # Zoom
    z_pad = int(target_h * 0.7)
    zoom = res[cy-z_pad:cy+z_pad, cx-z_pad:cx+z_pad]
    zoom_large = cv2.resize(zoom, (320, 320), interpolation=cv2.INTER_LANCZOS4)
    blur = cv2.GaussianBlur(zoom_large, (0, 0), 1.0)
    zoom_sharp = cv2.addWeighted(zoom_large, 1.35, blur, -0.35, 0)
    
    cv2.imwrite("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/test_b_seamless_zoom.jpg", zoom_sharp)
    print("SUCCESS: wrote test_b_seamless_zoom.jpg")

if __name__ == '__main__':
    test_approach_b_fix()
