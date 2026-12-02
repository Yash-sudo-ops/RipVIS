import cv2
import numpy as np

def extract_swimmer_mask(crop_resized):
    crop_lab = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2LAB)
    border = np.concatenate([
        crop_lab[:3, :].reshape(-1, 3),
        crop_lab[-3:, :].reshape(-1, 3),
        crop_lab[:, :3].reshape(-1, 3),
        crop_lab[:, -3:].reshape(-1, 3),
    ], axis=0)
    bg_med = np.median(border, axis=0)
    bg_std = np.std(border, axis=0) + 1e-3
    dist = np.sqrt(np.sum(((crop_lab.astype(np.float32) - bg_med) / bg_std) ** 2, axis=2))
    
    r, g, b = crop_resized[..., 2].astype(float), crop_resized[..., 1].astype(float), crop_resized[..., 0].astype(float)
    val = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2HSV)[..., 2]
    
    fg = (dist > 1.35) | (val < 50) | (r > b + 4)
    mask = fg.astype(np.uint8) * 255
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)
    
    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        keep = np.zeros_like(mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.10:
                keep[labels == i] = 255
        mask = keep
        
    mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    return mask

def test_pure_poisson():
    crop = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/mobdrone_swimmers/mob_crop_22_DJI_0804_0004_20m_1050.png")
    bg = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/ripvis_backgrounds/video_106_frames_frame_0000.jpg")
    bg_h, bg_w = bg.shape[:2]
    
    target_h = int(bg_h * 0.075)
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))
    
    crop_sharp = cv2.addWeighted(crop, 1.25, cv2.GaussianBlur(crop, (0, 0), 1.0), -0.25, 0)
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
    
    pad = 24
    crop_padded = cv2.copyMakeBorder(crop_resized, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    mask = extract_swimmer_mask(crop_resized)
    mask_padded = cv2.copyMakeBorder(mask, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    mask_padded = cv2.GaussianBlur(mask_padded, (5, 5), 1.2)
    
    cx, cy = int(bg_w * 0.55), int(bg_h * 0.45)
    center = (cx, cy)
    
    # 1. Pure Poisson Clone without Reinhard color distortion
    res_pure = cv2.seamlessClone(crop_padded, bg, mask_padded, center, cv2.NORMAL_CLONE)
    
    z_pad = int(target_h * 0.65)
    zoom = res_pure[max(0, cy-z_pad):min(bg_h, cy+z_pad), max(0, cx-z_pad):min(bg_w, cx+z_pad)]
    zoom_large = cv2.resize(zoom, (320, 320), interpolation=cv2.INTER_LANCZOS4)
    
    cv2.imwrite("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/test_pure_poisson_zoom.jpg", zoom_large)
    print("Wrote test_pure_poisson_zoom.jpg")

if __name__ == '__main__':
    test_pure_poisson()
