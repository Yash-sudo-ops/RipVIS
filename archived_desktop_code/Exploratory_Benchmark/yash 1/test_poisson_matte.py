import cv2
import numpy as np

def reinhard_color_transfer(source_bgr, target_bgr):
    """Transfers the color palette of target_bgr to source_bgr in Lab space."""
    s_lab = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    t_lab = cv2.cvtColor(target_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)

    s_mean, s_std = np.mean(s_lab, axis=(0, 1)), np.std(s_lab, axis=(0, 1)) + 1e-4
    t_mean, t_std = np.mean(t_lab, axis=(0, 1)), np.std(t_lab, axis=(0, 1)) + 1e-4

    res_lab = (s_lab - s_mean) * (t_std / s_std) + t_mean
    res_lab = np.clip(res_lab, 0, 255).astype(np.uint8)
    return cv2.cvtColor(res_lab, cv2.COLOR_LAB2BGR)

def extract_tight_swimmer_mask(crop_bgr):
    h, w = crop_bgr.shape[:2]
    crop_lab = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2LAB)
    
    pad_y = max(3, int(h * 0.08))
    pad_x = max(3, int(w * 0.08))
    border = np.concatenate([
        crop_lab[:pad_y, :].reshape(-1, 3),
        crop_lab[-pad_y:, :].reshape(-1, 3),
        crop_lab[:, :pad_x].reshape(-1, 3),
        crop_lab[:, -pad_x:].reshape(-1, 3),
    ], axis=0)
    bg_med = np.median(border, axis=0)
    bg_std = np.std(border, axis=0) + 1e-3
    color_dist = np.sqrt(np.sum(((crop_lab.astype(np.float32) - bg_med) / bg_std) ** 2, axis=2))
    
    r, g, b = crop_bgr[..., 2].astype(float), crop_bgr[..., 1].astype(float), crop_bgr[..., 0].astype(float)
    hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    val = hsv[..., 2]
    
    # Swimmer body & immediate water displacement
    is_swimmer = (color_dist > 1.35) | (val < 50) | (r > b + 4)
    mask = is_swimmer.astype(np.uint8) * 255
    
    # Morphological clean
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)
    
    # Keep largest components
    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        # Keep components with area > 5% of max area
        max_area = np.max(stats[1:, cv2.CC_STAT_AREA])
        keep = np.zeros_like(mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_area * 0.15:
                keep[labels == i] = 255
        mask = keep
        
    # Dilate by 5 pixels for seamless boundary blending
    k_dil = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    mask_dilated = cv2.dilate(mask, k_dil, iterations=1)
    
    return mask_dilated

def test_poisson_matte():
    crop = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/mobdrone_swimmers/mob_crop_97_DJI_0915_0031_20m_1290.png")
    bg = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/ripvis_backgrounds/video_106_frames_frame_0000.jpg")
    
    bg_h, bg_w = bg.shape[:2]
    target_h = 80
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))
    
    # Resize crop
    crop_sharp = cv2.addWeighted(crop, 1.3, cv2.GaussianBlur(crop, (0, 0), 1.0), -0.3, 0)
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
    
    cx, cy = int(bg_w * 0.55), int(bg_h * 0.45)
    x1 = cx - target_w // 2
    y1 = cy - target_h // 2
    x2 = x1 + target_w
    y2 = y1 + target_h
    
    bg_patch = bg[y1:y2, x1:x2]
    crop_matched = reinhard_color_transfer(crop_resized, bg_patch)
    
    # Tight mask
    tight_mask = extract_tight_swimmer_mask(crop_resized)
    
    # Poisson seamless clone
    center = (cx, cy)
    seamless_tight = cv2.seamlessClone(crop_matched, bg, tight_mask, center, cv2.NORMAL_CLONE)
    
    pad = 50
    zoom = seamless_tight[max(0, y1-pad):min(bg_h, y2+pad), max(0, x1-pad):min(bg_w, x2+pad)]
    zoom_large = cv2.resize(zoom, (320, 320), interpolation=cv2.INTER_LANCZOS4)
    
    cv2.imwrite("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/test_poisson_tight.jpg", zoom_large)
    print("Wrote test_poisson_tight.jpg")

if __name__ == '__main__':
    test_poisson_matte()
