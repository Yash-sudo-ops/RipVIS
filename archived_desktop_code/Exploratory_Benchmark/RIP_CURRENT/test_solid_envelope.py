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

def test_solid_envelope():
    crop = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/mobdrone_swimmers/mob_crop_97_DJI_0915_0031_20m_1290.png")
    bg = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/ripvis_backgrounds/video_19_frames_frame_0000.jpg")
    bg_h, bg_w = bg.shape[:2]
    
    target_h = int(bg_h * 0.075)
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))
    
    crop_sharp = cv2.addWeighted(crop, 1.25, cv2.GaussianBlur(crop, (0, 0), 1.0), -0.25, 0)
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
    
    # Pad by 24px
    pad = 24
    crop_padded = cv2.copyMakeBorder(crop_resized, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    
    # Swimmer solid mask
    h, w = crop_resized.shape[:2]
    crop_lab = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2LAB)
    border = np.concatenate([crop_lab[:3, :].reshape(-1,3), crop_lab[-3:, :].reshape(-1,3), crop_lab[:, :3].reshape(-1,3), crop_lab[:, -3:].reshape(-1,3)], axis=0)
    bg_med = np.median(border, axis=0)
    bg_std = np.std(border, axis=0) + 1e-3
    dist = np.sqrt(np.sum(((crop_lab.astype(np.float32) - bg_med) / bg_std) ** 2, axis=2))
    r, b = crop_resized[..., 2].astype(float), crop_resized[..., 0].astype(float)
    val = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2HSV)[..., 2]
    fg = (dist > 1.35) | (val < 50) | (r > b + 4)
    mask = fg.astype(np.uint8) * 255
    
    # Morphological CLOSE to fill all internal holes so mask is completely SOLID
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        keep = np.zeros_like(mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.10:
                keep[labels == i] = 255
        mask = keep
        
    # Dilate by 5 pixels (solid continuous envelope)
    mask_dilated = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    mask_padded = cv2.copyMakeBorder(mask_dilated, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    mask_padded = cv2.GaussianBlur(mask_padded, (5, 5), 1.2)
    
    cx, cy = int(bg_w * 0.55), int(bg_h * 0.45)
    pw, ph = crop_padded.shape[1], crop_padded.shape[0]
    bg_patch = bg[cy - ph//2 : cy - ph//2 + ph, cx - pw//2 : cx - pw//2 + pw]
    crop_matched = reinhard_color_transfer(crop_padded, bg_patch)
    
    result = cv2.seamlessClone(crop_matched, bg, mask_padded, (cx, cy), cv2.NORMAL_CLONE)
    
    z_pad = int(target_h * 0.70)
    zoom = result[cy - z_pad : cy + z_pad, cx - z_pad : cx + z_pad]
    zoom_large = cv2.resize(zoom, (320, 320), interpolation=cv2.INTER_LANCZOS4)
    blur = cv2.GaussianBlur(zoom_large, (0, 0), 1.0)
    zoom_sharp = cv2.addWeighted(zoom_large, 1.35, blur, -0.35, 0)
    
    cv2.imwrite("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/test_solid_envelope_zoom.jpg", zoom_sharp)
    print("SUCCESS: wrote test_solid_envelope_zoom.jpg")

if __name__ == '__main__':
    test_solid_envelope()
