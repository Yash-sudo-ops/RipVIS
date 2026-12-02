import cv2
import numpy as np
from pathlib import Path

def test_preserved_cloning():
    crop_path = "data/mobdrone_swimmers/mob_crop_22_DJI_0804_0004_20m_1050.png"
    bg_path = "data/ripvis_backgrounds/video_106_frames_frame_0000.jpg"
    
    crop = cv2.imread(crop_path)
    bg = cv2.imread(bg_path)
    bg_h, bg_w = bg.shape[:2]
    
    target_h = 110
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))
    
    # 1. Sharpen crop
    blur = cv2.GaussianBlur(crop, (0, 0), 1.0)
    crop_sharp = cv2.addWeighted(crop, 1.40, blur, -0.40, 0)
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
    
    # 2. Extract clean mask
    h, w = crop_resized.shape[:2]
    lab = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2LAB)
    border = np.concatenate([lab[:4, :].reshape(-1,3), lab[-4:, :].reshape(-1,3), lab[:, :4].reshape(-1,3), lab[:, -4:].reshape(-1,3)], axis=0)
    bg_med = np.median(border, axis=0)
    bg_std = np.std(border, axis=0) + 1e-3
    dist = np.sqrt(np.sum(((lab.astype(np.float32) - bg_med) / bg_std) ** 2, axis=2))
    r, b = crop_resized[..., 2].astype(float), crop_resized[..., 0].astype(float)
    val = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2HSV)[..., 2]
    
    fg = (dist > 1.35) | (val < 48) | (r > b + 4)
    mask = fg.astype(np.uint8) * 255
    
    y_g, x_g = np.mgrid[:h, :w]
    cy_m, cx_m = h / 2.0, w / 2.0
    ellip = ((x_g - cx_m)/(w * 0.48))**2 + ((y_g - cy_m)/(h * 0.48))**2 <= 1.0
    mask = cv2.bitwise_and(mask, (ellip.astype(np.uint8) * 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    
    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        keep = np.zeros_like(mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.12:
                keep[labels == i] = 255
        mask = keep
        
    mask_dilated = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    
    pad = 28
    crop_padded = cv2.copyMakeBorder(crop_resized, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    mask_padded = cv2.copyMakeBorder(mask_dilated, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    mask_padded = cv2.GaussianBlur(mask_padded, (5, 5), 1.2)
    
    cx, cy = 800, 480
    pw, ph = crop_padded.shape[1], crop_padded.shape[0]
    extra_m = 20
    px1 = max(0, cx - pw // 2 - extra_m)
    py1 = max(0, cy - ph // 2 - extra_m)
    px2 = min(bg_w, px1 + pw + 2 * extra_m)
    py2 = min(bg_h, py1 + ph + 2 * extra_m)
    
    local_bg = bg[py1:py2, px1:px2].copy()
    local_cx = cx - px1
    local_cy = cy - py1
    
    # Reinhard color transfer ONLY to match water tones
    s_lab = cv2.cvtColor(crop_padded, cv2.COLOR_BGR2LAB).astype(np.float32)
    t_lab = cv2.cvtColor(local_bg, cv2.COLOR_BGR2LAB).astype(np.float32)
    sm, ss = np.mean(s_lab, axis=(0, 1)), np.std(s_lab, axis=(0, 1)) + 1e-4
    tm, ts = np.mean(t_lab, axis=(0, 1)), np.std(t_lab, axis=(0, 1)) + 1e-4
    water_transferred = np.clip((s_lab - sm) * (ts / ss) + tm, 0, 255).astype(np.uint8)
    water_transferred = cv2.cvtColor(water_transferred, cv2.COLOR_LAB2BGR)
    
    # Selective color preservation:
    # Swimmer core retains original rich skin and wetsuit tones (only luminance L matched to local ambient lighting)
    # Water surrounding swimmer gets full water_transferred
    core_mask_padded = cv2.copyMakeBorder(mask, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    core_alpha = (core_mask_padded.astype(np.float32) / 255.0)[:, :, None]
    
    # Luminance-only adaptation for swimmer (prevents turning skin green/blue while matching sunlight)
    orig_lab = cv2.cvtColor(crop_padded, cv2.COLOR_BGR2LAB)
    l_orig, a_orig, b_orig = cv2.split(orig_lab)
    l_target_mean = np.mean(t_lab[:, :, 0])
    l_orig_mean = np.mean(l_orig)
    l_adjusted = np.clip(l_orig.astype(float) * (l_target_mean / max(1.0, l_orig_mean)), 0, 255).astype(np.uint8)
    swimmer_sunlit = cv2.cvtColor(cv2.merge([l_adjusted, a_orig, b_orig]), cv2.COLOR_LAB2BGR)
    
    # Combine: swimmer gets sunlit original colors, surrounding water gets water_transferred
    composite_source = (swimmer_sunlit.astype(np.float32) * core_alpha + water_transferred.astype(np.float32) * (1.0 - core_alpha)).astype(np.uint8)
    
    # Seamless clone
    local_cloned = cv2.seamlessClone(composite_source, local_bg, mask_padded, (local_cx, local_cy), cv2.NORMAL_CLONE)
    
    # Re-apply crisp core on top to ensure 0% blur on facial details and wetsuit
    # Soft distance transform for sub-pixel anti-aliasing
    dist_in = cv2.distanceTransform(core_mask_padded, cv2.DIST_L2, 3)
    dist_out = cv2.distanceTransform(255 - core_mask_padded, cv2.DIST_L2, 3)
    anti_aliased_alpha = np.clip((dist_in - dist_out + 0.8) / 1.6, 0.0, 1.0)[:, :, None]
    
    # Physical depth gradient on core: head is 100% crisp, legs blend with cloned water
    y_norm = np.linspace(0, 1, ph)[:, None, None]
    depth_factor = np.clip((y_norm - 0.28) / 0.72, 0.0, 0.65)  # Max 65% water fade on feet
    
    # Paste back onto local_cloned at the exact swimmer location
    oy1 = local_cy - ph // 2
    ox1 = local_cx - pw // 2
    local_sub = local_cloned[oy1:oy1+ph, ox1:ox1+pw].astype(np.float32)
    swimmer_crisp_layer = swimmer_sunlit.astype(np.float32) * (1.0 - depth_factor) + local_sub * depth_factor
    local_cloned[oy1:oy1+ph, ox1:ox1+pw] = (swimmer_crisp_layer * anti_aliased_alpha + local_sub * (1.0 - anti_aliased_alpha)).astype(np.uint8)
    
    result = bg.copy()
    result[py1:py2, px1:px2] = local_cloned
    
    # Zoom preview
    z_pad = int(target_h * 0.70)
    crop_z = result[cy - z_pad:cy + z_pad, cx - z_pad:cx + z_pad]
    zoom = cv2.resize(crop_z, (320, 320), interpolation=cv2.INTER_LANCZOS4)
    blur_z = cv2.GaussianBlur(zoom, (0, 0), 1.0)
    zoom_sharp = cv2.addWeighted(zoom, 1.35, blur_z, -0.35, 0)
    
    cv2.putText(zoom_sharp, "Realistic Crisp Swimmer (Alt 20m)", (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
    cv2.putText(zoom_sharp, "Sharp Core + Seamless Water", (10, 305), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (0, 255, 0), 2)
    
    result[20:340, bg_w - 340:bg_w - 20] = zoom_sharp
    cv2.rectangle(result, (bg_w - 340, 20), (bg_w - 20, 340), (0, 255, 255), 2)
    cv2.rectangle(result, (cx - target_w//2, cy - target_h//2), (cx + target_w//2, cy + target_h//2), (0, 255, 0), 2)
    
    out_file = "/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/test_perfect_realistic.jpg"
    cv2.imwrite(out_file, result, [cv2.IMWRITE_JPEG_QUALITY, 96])
    print(f"Saved: {out_file}")

if __name__ == "__main__":
    test_preserved_cloning()
