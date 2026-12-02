import cv2
import numpy as np
from pathlib import Path

def reinhard_color_transfer(source_bgr, target_bgr):
    s_lab = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    t_lab = cv2.cvtColor(target_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    s_mean, s_std = np.mean(s_lab, axis=(0, 1)), np.std(s_lab, axis=(0, 1)) + 1e-4
    t_mean, t_std = np.mean(t_lab, axis=(0, 1)), np.std(t_lab, axis=(0, 1)) + 1e-4
    res_lab = (s_lab - s_mean) * (t_std / s_std) + t_mean
    res_lab = np.clip(res_lab, 0, 255).astype(np.uint8)
    return cv2.cvtColor(res_lab, cv2.COLOR_LAB2BGR)

def test_blend_variations():
    crop_path = 'data/mobdrone_swimmers/mob_crop_17_DJI_0804_0004_20m_150.png'
    bg_path = 'data/ripvis_backgrounds/video_106_frames_frame_0000.jpg'
    
    crop = cv2.imread(crop_path)
    bg = cv2.imread(bg_path)
    bg_h, bg_w = bg.shape[:2]
    
    target_h = 110
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))
    
    # Pre-sharpen crop slightly
    blur = cv2.GaussianBlur(crop, (0, 0), 1.0)
    crop_sharp = cv2.addWeighted(crop, 1.30, blur, -0.30, 0)
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
    
    h, w = crop_resized.shape[:2]
    pad = 28
    crop_padded = cv2.copyMakeBorder(crop_resized, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    
    # Fixed placement location from preview_fast_crisp_2:
    # Let's inspect where it was placed: around x=1180, y=550
    cx, cy = int(bg_w * 0.63), int(bg_h * 0.58)
    
    pw, ph = crop_padded.shape[1], crop_padded.shape[0]
    extra_m = 20
    px1 = max(0, cx - pw // 2 - extra_m)
    py1 = max(0, cy - ph // 2 - extra_m)
    px2 = min(bg_w, px1 + pw + 2 * extra_m)
    py2 = min(bg_h, py1 + ph + 2 * extra_m)
    
    local_bg = bg[py1:py2, px1:px2].copy()
    local_cx = cx - px1
    local_cy = cy - py1
    
    crop_matched = reinhard_color_transfer(crop_padded, local_bg)
    
    # Let's test 3 different masking / blending strategies to eliminate the distortion:
    
    # STRATEGY 1: Accurate Silhouette Mask (TIGHT to the swimmer, NO large morph close or dilate)
    # Swimmer body in crop_resized:
    lab = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2LAB)
    border = np.concatenate([lab[:4, :].reshape(-1,3), lab[-4:, :].reshape(-1,3), lab[:, :4].reshape(-1,3), lab[:, -4:].reshape(-1,3)], axis=0)
    bg_med = np.median(border, axis=0)
    bg_std = np.std(border, axis=0) + 1e-3
    dist = np.sqrt(np.sum(((lab.astype(np.float32) - bg_med) / bg_std) ** 2, axis=2))
    
    r = crop_resized[..., 2].astype(float)
    g = crop_resized[..., 1].astype(float)
    b = crop_resized[..., 0].astype(float)
    val = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2HSV)[..., 2]
    
    # Tight body mask:
    # 1. Dark wetsuit / torso / legs
    # 2. Skin tone (face, arms): r > b + 6 and r > g - 5
    is_skin = (r > b + 6) & (val > 50)
    is_wetsuit = (val < 52)
    is_distinct = (dist > 1.8) & (val < 160) # exclude bright white water ripples/reflections!
    
    tight_fg = (is_skin | is_wetsuit | is_distinct)
    mask1 = tight_fg.astype(np.uint8) * 255
    # Small morphological clean-up (only (3,3), NOT (9,9) so we don't grab surrounding water)
    mask1 = cv2.morphologyEx(mask1, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    mask1 = cv2.morphologyEx(mask1, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    
    # Keep only connected components connected to the swimmer center
    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask1)
    if num > 1:
        keep = np.zeros_like(mask1)
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.15:
                keep[labels == i] = 255
        mask1 = keep
        
    cv2.imwrite('mask_tight_body.png', mask1)
    
    # Dilate only 1-2 pixels for smooth anti-aliased edge
    mask1_padded = cv2.copyMakeBorder(mask1, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    mask1_dilated = cv2.dilate(mask1_padded, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    mask1_blurred = cv2.GaussianBlur(mask1_dilated, (3, 3), 0.8)
    
    # Clone with tight mask
    cloned1 = cv2.seamlessClone(crop_matched, local_bg, mask1_blurred, (local_cx, local_cy), cv2.NORMAL_CLONE)
    res1 = bg.copy()
    res1[py1:py2, px1:px2] = cloned1
    
    # STRATEGY 2: Seamless Optical Alpha Blend + Meniscus Waterline (Zero Poisson Water Bleed)
    # The swimmer core is sharp and color-transferred, blended with smooth alpha
    alpha_matte = (mask1_blurred.astype(np.float32) / 255.0)[..., None]
    
    # Water background inside patch:
    # Create an aligned patch
    sw_patch = np.zeros_like(local_bg)
    sw_mask = np.zeros((local_bg.shape[0], local_bg.shape[1], 1), dtype=np.float32)
    
    sy1 = local_cy - ph // 2
    sy2 = sy1 + ph
    sx1 = local_cx - pw // 2
    sx2 = sx1 + pw
    
    sw_patch[sy1:sy2, sx1:sx2] = crop_matched
    sw_mask[sy1:sy2, sx1:sx2] = alpha_matte
    
    # Beer-Lambert optical immersion on lower body:
    # Lower 60% of swimmer gets subtle water tint from local_bg
    y_idx = np.linspace(0, 1, local_bg.shape[0])[:, None, None]
    submersion_depth = np.clip((y_idx - 0.35) / 0.65, 0.0, 1.0)
    attenuation = np.exp(-0.45 * submersion_depth)
    
    sw_submerged = sw_patch.astype(np.float32) * attenuation + local_bg.astype(np.float32) * (1.0 - attenuation)
    comp2 = (sw_submerged * sw_mask + local_bg.astype(np.float32) * (1.0 - sw_mask)).astype(np.uint8)
    
    # Add subtle waterline meniscus along the border
    edge_mask = cv2.morphologyEx((sw_mask[..., 0] > 0.2).astype(np.uint8), cv2.MORPH_GRADIENT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    edge_3d = (edge_mask[..., None].astype(np.float32) * 0.35)
    comp2 = np.clip(comp2.astype(np.float32) + edge_3d * 200, 0, 255).astype(np.uint8)
    
    res2 = bg.copy()
    res2[py1:py2, px1:px2] = comp2
    
    # STRATEGY 3: MIXED_CLONE with tight mask (Seamlessly integrates lighting without ghosting)
    cloned3 = cv2.seamlessClone(crop_matched, local_bg, mask1_blurred, (local_cx, local_cy), cv2.MIXED_CLONE)
    res3 = bg.copy()
    res3[py1:py2, px1:px2] = cloned3
    
    # Generate zoom comparisons
    z_pad = int(target_h * 0.70)
    zx1, zy1 = max(0, cx - z_pad), max(0, cy - z_pad)
    zx2, zy2 = min(bg_w, cx + z_pad), min(bg_h, cy + z_pad)
    
    for idx, (res_img, label) in enumerate([(res1, "Tight_NORMAL_CLONE"), (res2, "Optical_Alpha_Immersion"), (res3, "Tight_MIXED_CLONE")]):
        preview = res_img.copy()
        cv2.rectangle(preview, (cx - target_w//2, cy - target_h//2), (cx + target_w//2, cy + target_h//2), (0, 255, 0), 2)
        
        zoom_raw = res_img[zy1:zy2, zx1:zx2]
        zoom_320 = cv2.resize(zoom_raw, (320, 320), interpolation=cv2.INTER_LANCZOS4)
        cv2.putText(zoom_320, f"{label}", (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
        
        preview[20:340, bg_w - 340:bg_w - 20] = zoom_320
        cv2.rectangle(preview, (bg_w - 340, 20), (bg_w - 20, 340), (0, 255, 255), 2)
        
        out_file = f"comparison_fix_{idx+1}_{label}.jpg"
        cv2.imwrite(out_file, preview, [cv2.IMWRITE_JPEG_QUALITY, 96])
        print(f"Saved {out_file}")

if __name__ == '__main__':
    test_blend_variations()
