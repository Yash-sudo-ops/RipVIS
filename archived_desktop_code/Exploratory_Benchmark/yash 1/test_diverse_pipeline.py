import cv2
import numpy as np
from pathlib import Path
import random

def reinhard_color_transfer(source_bgr, target_bgr):
    s_lab = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    t_lab = cv2.cvtColor(target_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    s_mean, s_std = np.mean(s_lab, axis=(0, 1)), np.std(s_lab, axis=(0, 1)) + 1e-4
    t_mean, t_std = np.mean(t_lab, axis=(0, 1)), np.std(t_lab, axis=(0, 1)) + 1e-4
    res_lab = (s_lab - s_mean) * (t_std / s_std) + t_mean
    res_lab = np.clip(res_lab, 0, 255).astype(np.uint8)
    return cv2.cvtColor(res_lab, cv2.COLOR_LAB2BGR)

def clean_photorealistic_blend(crop_path, bg_path, out_preview_path, target_h=110, alt_m=20):
    crop = cv2.imread(str(crop_path))
    bg = cv2.imread(str(bg_path))
    bg_h, bg_w = bg.shape[:2]

    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))

    # 1. Edge-preserving pre-sharpening
    blur = cv2.GaussianBlur(crop, (0, 0), 1.0)
    crop_sharp = cv2.addWeighted(crop, 1.30, blur, -0.30, 0)
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)

    # 2. Extract TRUE swimmer body
    h, w = crop_resized.shape[:2]
    lab = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2LAB)
    
    border = np.concatenate([
        lab[:4, :].reshape(-1,3), 
        lab[-4:, :].reshape(-1,3), 
        lab[:, :4].reshape(-1,3), 
        lab[:, -4:].reshape(-1,3)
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

    # Skin criteria (face, arm, hands)
    is_skin = (r > b + 5) & (r > g - 4) & (val > 40)
    # Wetsuit / dark swimsuit
    is_wetsuit = (val < 50)
    # Submerged body features (exclude bright splash bubbles)
    is_bubble_splash = (val > 140) & (sat < 40)
    is_body = (dist > 1.55) & (~is_bubble_splash)

    swimmer_mask = (is_skin | is_wetsuit | is_body).astype(np.uint8) * 255

    # Elliptical guide
    y_g, x_g = np.mgrid[:h, :w]
    cy_m, cx_m = h / 2.0, w / 2.0
    ellip = ((x_g - cx_m)/(w * 0.46))**2 + ((y_g - cy_m)/(h * 0.46))**2 <= 1.0
    swimmer_mask = cv2.bitwise_and(swimmer_mask, (ellip.astype(np.uint8) * 255))

    # Morphological cleaning
    k3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    k5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    swimmer_mask = cv2.morphologyEx(swimmer_mask, cv2.MORPH_OPEN, k3)
    swimmer_mask = cv2.morphologyEx(swimmer_mask, cv2.MORPH_CLOSE, k5)

    # Connected components
    num, labels, stats, _ = cv2.connectedComponentsWithStats(swimmer_mask)
    if num > 1:
        keep = np.zeros_like(swimmer_mask)
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.12:
                keep[labels == i] = 255
        swimmer_mask = keep

    # Smooth source water outside the swimmer mask to eliminate ripple gradients
    water_bg_smooth = cv2.GaussianBlur(crop_resized, (15, 15), 5.0)
    swimmer_soft = cv2.GaussianBlur(swimmer_mask, (3, 3), 0.8).astype(np.float32) / 255.0
    crop_cleaned = (crop_resized.astype(np.float32) * swimmer_soft[..., None] + 
                    water_bg_smooth.astype(np.float32) * (1.0 - swimmer_soft[..., None])).astype(np.uint8)

    pad = 28
    crop_padded = cv2.copyMakeBorder(crop_cleaned, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    
    # 3px dilation for subtle contact anti-aliasing
    mask_contact = cv2.dilate(swimmer_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    mask_padded = cv2.copyMakeBorder(mask_contact, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    mask_padded = cv2.GaussianBlur(mask_padded, (5, 5), 1.2)

    # Ocean water placement: find open water
    b_ch, g_ch, r_ch = cv2.split(bg)
    is_ocean = (
        (b_ch.astype(int) > r_ch.astype(int) + 12) &
        (g_ch.astype(int) > r_ch.astype(int) + 8) &
        (r_ch.astype(int) < 165) &
        (b_ch.astype(int) > 30) &
        ~((r_ch > 200) & (g_ch > 200) & (b_ch > 200))
    )
    ocean_mask = cv2.morphologyEx(is_ocean.astype(np.uint8), cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 25)))
    margin_x = max(160, target_w + 30)
    margin_y = max(160, target_h + 30)
    ocean_mask[:margin_y, :] = 0
    ocean_mask[bg_h - margin_y:, :] = 0
    ocean_mask[:, :margin_x] = 0
    ocean_mask[:, bg_w - margin_x:] = 0
    ocean_mask[:380, bg_w - 380:] = 0  # avoid top-right preview inset

    y_idx, x_idx = np.where(ocean_mask > 0)
    if len(y_idx) > 0:
        pick = np.random.randint(0, len(y_idx))
        cx, cy = int(x_idx[pick]), int(y_idx[pick])
    else:
        cx, cy = int(bg_w * 0.55), int(bg_h * 0.50)

    pw, ph = crop_padded.shape[1], crop_padded.shape[0]
    extra_m = 25
    px1 = max(0, cx - pw // 2 - extra_m)
    py1 = max(0, cy - ph // 2 - extra_m)
    px2 = min(bg_w, px1 + pw + 2 * extra_m)
    py2 = min(bg_h, py1 + ph + 2 * extra_m)

    local_bg = bg[py1:py2, px1:px2].copy()
    local_cx = cx - px1
    local_cy = cy - py1

    crop_matched = reinhard_color_transfer(crop_padded, local_bg)
    local_cloned = cv2.seamlessClone(crop_matched, local_bg, mask_padded, (local_cx, local_cy), cv2.NORMAL_CLONE)

    result_bg = bg.copy()
    result_bg[py1:py2, px1:px2] = local_cloned

    # Swimmer bounding box
    bx1 = max(0, cx - target_w // 2)
    by1 = max(0, cy - target_h // 2)
    bx2 = min(bg_w, bx1 + target_w)
    by2 = min(bg_h, by1 + target_h)

    # High-resolution zoom preview inset
    z_pad = int(target_h * 0.70)
    zx1, zy1 = max(0, cx - z_pad), max(0, cy - z_pad)
    zx2, zy2 = min(bg_w, cx + z_pad), min(bg_h, cy + z_pad)
    zoom_raw = result_bg[zy1:zy2, zx1:zx2]

    preview_img = result_bg.copy()
    cv2.rectangle(preview_img, (bx1, by1), (bx2, by2), (0, 255, 0), 2)

    if zoom_raw.size > 0:
        zoom_320 = cv2.resize(zoom_raw, (320, 320), interpolation=cv2.INTER_LANCZOS4)
        blur_z = cv2.GaussianBlur(zoom_320, (0, 0), 1.0)
        zoom_sharp = cv2.addWeighted(zoom_320, 1.25, blur_z, -0.25, 0)

        cv2.putText(zoom_sharp, f"H={target_h}px (Alt {alt_m}m)", (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
        cv2.putText(zoom_sharp, "Photorealistic Ocean Submersion", (12, 305), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (0, 255, 0), 2)

        preview_img[20:340, bg_w - 340:bg_w - 20] = zoom_sharp
        cv2.rectangle(preview_img, (bg_w - 340, 20), (bg_w - 20, 340), (0, 255, 255), 2)

    cv2.imwrite(str(out_preview_path), preview_img, [cv2.IMWRITE_JPEG_QUALITY, 96])
    print(f"Generated: {out_preview_path}")

if __name__ == '__main__':
    # Test on 3 diverse combinations
    clean_photorealistic_blend(
        'data/mobdrone_swimmers/mob_crop_17_DJI_0804_0004_20m_150.png',
        'data/ripvis_backgrounds/video_106_frames_frame_0000.jpg',
        'test_diverse_1_turq_swimmer.jpg',
        target_h=110, alt_m=20
    )
    clean_photorealistic_blend(
        'data/mobdrone_swimmers/mob_crop_22_DJI_0804_0004_20m_1050.png',
        'data/ripvis_backgrounds/video_19_frames_frame_0000.jpg',
        'test_diverse_2_wavy_backstroke.jpg',
        target_h=105, alt_m=20
    )
    clean_photorealistic_blend(
        'data/mobdrone_swimmers/mob_crop_12_DJI_0804_0004_20m_90.png',
        'data/ripvis_backgrounds/video_91_frames_frame_0000.jpg',
        'test_diverse_3_rip_wetsuit.jpg',
        target_h=95, alt_m=25
    )
