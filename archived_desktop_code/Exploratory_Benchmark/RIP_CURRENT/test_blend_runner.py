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

def blend_one(crop_path, bg_path, out_preview, cx, cy, target_h=105, fix_splash=False, method_name="Approach A"):
    crop = cv2.imread(str(crop_path))
    bg = cv2.imread(str(bg_path))
    bg_h, bg_w = bg.shape[:2]

    # 1. Edge-preserving pre-sharpening
    blur = cv2.GaussianBlur(crop, (0, 0), 1.0)
    crop_sharp = cv2.addWeighted(crop, 1.35, blur, -0.35, 0)

    # 2. Resizing
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)

    # 3. Clean solid silhouette matte
    h, w = crop_resized.shape[:2]
    lab = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2LAB)
    border = np.concatenate([
        lab[:4, :].reshape(-1, 3),
        lab[-4:, :].reshape(-1, 3),
        lab[:, :4].reshape(-1, 3),
        lab[:, -4:].reshape(-1, 3)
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

    is_skin = (r > b + 4) & (r > g - 4) & (val > 38)
    is_wetsuit = (val < 48)
    is_bright = (r > 130) & (g > 130) & (b > 130) & (dist > 1.3)
    
    if fix_splash:
        is_splash = (val > 140) & (sat < 40)
        is_body = (dist > 1.6) & (~is_splash)
        mask = (is_skin | is_wetsuit | is_bright | is_body).astype(np.uint8) * 255
    else:
        is_body = (dist > 1.35) | (r > b + 4)
        mask = (is_skin | is_wetsuit | is_bright | is_body).astype(np.uint8) * 255

    # Elliptical weighting
    y_g, x_g = np.mgrid[:h, :w]
    cy_m, cx_m = h / 2.0, w / 2.0
    ellip = ((x_g - cx_m)/(w * 0.47))**2 + ((y_g - cy_m)/(h * 0.47))**2 <= 1.0
    mask = cv2.bitwise_and(mask, (ellip.astype(np.uint8) * 255))

    # Fill holes and keep dominant components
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

    pad = 28
    if fix_splash:
        # Inpaint/smooth only for crops that have splash artifacts
        water_bg_smooth = cv2.GaussianBlur(crop_resized, (15, 15), 5.0)
        swimmer_soft = cv2.GaussianBlur(mask, (3, 3), 0.8).astype(np.float32) / 255.0
        crop_cleaned = (crop_resized.astype(np.float32) * swimmer_soft[..., None] + 
                        water_bg_smooth.astype(np.float32) * (1.0 - swimmer_soft[..., None])).astype(np.uint8)
        crop_padded = cv2.copyMakeBorder(crop_cleaned, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
        mask_dilated = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    else:
        # Exactly like preview_fast_crisp_1
        crop_padded = cv2.copyMakeBorder(crop_resized, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
        mask_dilated = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))

    mask_padded = cv2.copyMakeBorder(mask_dilated, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    mask_padded = cv2.GaussianBlur(mask_padded, (5, 5), 1.2)

    # Local Patch Seamless Clone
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

    # 320x320 Zoom Preview
    z_pad = int(target_h * 0.70)
    zx1, zy1 = max(0, cx - z_pad), max(0, cy - z_pad)
    zx2, zy2 = min(bg_w, cx + z_pad), min(bg_h, cy + z_pad)
    zoom_raw = result_bg[zy1:zy2, zx1:zx2]

    preview_img = result_bg.copy()
    cv2.rectangle(preview_img, (bx1, by1), (bx2, by2), (0, 255, 0), 2)

    if zoom_raw.size > 0:
        zoom_320 = cv2.resize(zoom_raw, (320, 320), interpolation=cv2.INTER_LANCZOS4)
        blur_z = cv2.GaussianBlur(zoom_320, (0, 0), 1.0)
        zoom_sharp = cv2.addWeighted(zoom_320, 1.30, blur_z, -0.30, 0)

        cv2.putText(zoom_sharp, f"H={target_h}px | {method_name}", (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
        cv2.putText(zoom_sharp, "Submerged Ocean Ground Truth", (12, 305), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (0, 255, 0), 2)

        preview_img[20:340, bg_w - 340:bg_w - 20] = zoom_sharp
        cv2.rectangle(preview_img, (bg_w - 340, 20), (bg_w - 20, 340), (0, 255, 255), 2)

    cv2.imwrite(out_preview, preview_img, [cv2.IMWRITE_JPEG_QUALITY, 96])
    return bx1, by1, bx2, by2

# Test sample 1 and 2
blend_one(
    'data/mobdrone_swimmers/mob_crop_22_DJI_0804_0004_20m_1050.png',
    'data/ripvis_backgrounds/video_19_frames_frame_0000.jpg',
    'test_run_1.jpg',
    cx=743, cy=672, target_h=105, fix_splash=False, method_name="Approach A | Physics Poisson"
)

blend_one(
    'data/mobdrone_swimmers/mob_crop_17_DJI_0804_0004_20m_150.png',
    'data/ripvis_backgrounds/video_106_frames_frame_0000.jpg',
    'test_run_2.jpg',
    cx=1210, cy=626, target_h=110, fix_splash=True, method_name="Approach A | Physics Poisson"
)
print("Saved test_run_1.jpg and test_run_2.jpg")
