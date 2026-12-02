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

def test_padded_poisson():
    crop = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/mobdrone_swimmers/mob_crop_97_DJI_0915_0031_20m_1290.png")
    bg = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/ripvis_backgrounds/video_106_frames_frame_0000.jpg")
    
    bg_h, bg_w = bg.shape[:2]
    target_h = 80
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))
    
    crop_sharp = cv2.addWeighted(crop, 1.25, cv2.GaussianBlur(crop, (0, 0), 1.0), -0.25, 0)
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
    
    cx, cy = int(bg_w * 0.55), int(bg_h * 0.45)
    
    # Pad both crop and mask by 20px on all sides so mask NEVER touches the image border
    pad = 20
    crop_padded = cv2.copyMakeBorder(crop_resized, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    
    # Get patch from background matching padded size
    ph, pw = crop_padded.shape[:2]
    x1 = cx - pw // 2
    y1 = cy - ph // 2
    x2 = x1 + pw
    y2 = y1 + ph
    bg_patch = bg[y1:y2, x1:x2]
    
    crop_matched = reinhard_color_transfer(crop_padded, bg_patch)
    
    # Human segmentation on unpadded, then pad with 0s
    h, w = crop_resized.shape[:2]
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
    
    # Foreground mask
    fg = (dist > 1.4) | (val < 50) | (r > b + 4)
    mask = fg.astype(np.uint8) * 255
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)
    
    # Connected component
    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        keep = np.zeros_like(mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.10:
                keep[labels == i] = 255
        mask = keep
        
    # Dilate by 3 pixels
    mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    
    # Pad mask with ZEROES
    mask_padded = cv2.copyMakeBorder(mask, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    # Smooth edge
    mask_padded = cv2.GaussianBlur(mask_padded, (5, 5), 1.2)
    
    # Poisson clone
    center = (cx, cy)
    result = cv2.seamlessClone(crop_matched, bg, mask_padded, center, cv2.NORMAL_CLONE)
    
    # Zoom
    z_pad = 50
    zoom = result[max(0, cy-z_pad):min(bg_h, cy+z_pad), max(0, cx-z_pad):min(bg_w, cx+z_pad)]
    zoom_large = cv2.resize(zoom, (320, 320), interpolation=cv2.INTER_LANCZOS4)
    
    cv2.imwrite("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/test_poisson_perfect.jpg", zoom_large)
    print("Wrote test_poisson_perfect.jpg")

if __name__ == '__main__':
    test_padded_poisson()
