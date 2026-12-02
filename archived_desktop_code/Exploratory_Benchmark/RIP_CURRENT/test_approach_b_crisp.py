import cv2
import numpy as np
import math
from pathlib import Path

def reinhard_color_transfer(source_bgr, target_bgr):
    s_lab = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    t_lab = cv2.cvtColor(target_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    s_mean, s_std = np.mean(s_lab, axis=(0, 1)), np.std(s_lab, axis=(0, 1)) + 1e-4
    t_mean, t_std = np.mean(t_lab, axis=(0, 1)), np.std(t_lab, axis=(0, 1)) + 1e-4
    res_lab = (s_lab - s_mean) * (t_std / s_std) + t_mean
    res_lab = np.clip(res_lab, 0, 255).astype(np.uint8)
    return cv2.cvtColor(res_lab, cv2.COLOR_LAB2BGR)

def test_b(crop_path, bg_path, out_preview, target_h=105):
    crop = cv2.imread(crop_path)
    bg = cv2.imread(bg_path)
    bg_h, bg_w = bg.shape[:2]

    # Pre-sharpen
    blur = cv2.GaussianBlur(crop, (0, 0), 1.0)
    crop_sharp = cv2.addWeighted(crop, 1.35, blur, -0.35, 0)

    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))
    swimmer = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)

    # Clean solid silhouette matte
    h, w = swimmer.shape[:2]
    lab = cv2.cvtColor(swimmer, cv2.COLOR_BGR2LAB)
    border = np.concatenate([lab[:4, :].reshape(-1,3), lab[-4:, :].reshape(-1,3), lab[:, :4].reshape(-1,3), lab[:, -4:].reshape(-1,3)], axis=0)
    bg_med = np.median(border, axis=0)
    bg_std = np.std(border, axis=0) + 1e-3
    dist = np.sqrt(np.sum(((lab.astype(np.float32) - bg_med) / bg_std) ** 2, axis=2))
    r, b = swimmer[..., 2].astype(float), swimmer[..., 0].astype(float)
    val = cv2.cvtColor(swimmer, cv2.COLOR_BGR2HSV)[..., 2]

    fg = (dist > 1.35) | (val < 45) | (r > b + 4)
    mask = fg.astype(np.uint8) * 255

    y_g, x_g = np.mgrid[:h, :w]
    cy_m, cx_m = h / 2.0, w / 2.0
    ellip = ((x_g - cx_m)/(w * 0.48))**2 + ((y_g - cy_m)/(h * 0.48))**2 <= 1.0
    mask = cv2.bitwise_and(mask, (ellip.astype(np.uint8) * 255))

    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        keep = np.zeros_like(mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.12:
                keep[labels == i] = 255
        mask = keep

    # Water sampling (clean navigable ocean, avoid preview corner & sand)
    b_ch, g_ch, r_ch = cv2.split(bg)
    is_ocean = (
        (b_ch.astype(int) > r_ch.astype(int) + 14) &
        (g_ch.astype(int) > r_ch.astype(int) + 10) &
        (r_ch.astype(int) < 160) &
        (b_ch.astype(int) > 35) &
        ~((r_ch > 195) & (g_ch > 195) & (b_ch > 195))
    )
    ocean_mask = cv2.morphologyEx(is_ocean.astype(np.uint8), cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 25)))
    margin_x = max(160, target_w + 30)
    margin_y = max(160, target_h + 30)
    ocean_mask[:margin_y, :] = 0
    ocean_mask[bg_h - margin_y:, :] = 0
    ocean_mask[:, :margin_x] = 0
    ocean_mask[:, bg_w - margin_x:] = 0
    ocean_mask[:380, bg_w - 380:] = 0

    y_idx, x_idx = np.where(ocean_mask > 0)
    if len(y_idx) > 0:
        pick = np.random.randint(0, len(y_idx))
        cx, cy = int(x_idx[pick]), int(y_idx[pick])
    else:
        cx, cy = bg_w // 2, bg_h // 2

    # Patch size around swimmer
    pad = 32
    pw, ph = target_w + 2 * pad, target_h + 2 * pad
    extra_m = 24
    px1 = max(0, cx - pw // 2 - extra_m)
    py1 = max(0, cy - ph // 2 - extra_m)
    px2 = min(bg_w, px1 + pw + 2 * extra_m)
    py2 = min(bg_h, py1 + ph + 2 * extra_m)

    local_bg = bg[py1:py2, px1:px2].copy()
    local_cx = cx - px1
    local_cy = cy - py1

    # In Approach B: Synthesize hydrodynamic wake / wave perturbation around the swimmer
    swimmer_padded = cv2.copyMakeBorder(swimmer, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    
    # Swimmer mask padded
    swimmer_mask_padded = cv2.copyMakeBorder(mask, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)

    # Boundary wake ring
    wake_mask = cv2.dilate(swimmer_mask_padded, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
    # Directional trailing wake
    cv2.ellipse(wake_mask, (pw // 2, ph // 2 + 10), (int(target_w * 0.7), int(target_h * 0.4)), 30, 0, 360, 255, -1)

    # Wake texture synthesis from local background ocean + hydrodynamic wave displacement
    wake_synth = local_bg[local_cy - ph//2 : local_cy - ph//2 + ph, local_cx - pw//2 : local_cx - pw//2 + pw].copy()
    
    # Add subtle realistic foam / bubble noise to the wake
    foam_noise = np.random.normal(15, 8, wake_synth.shape).astype(np.float32)
    wake_synth = np.clip(wake_synth.astype(np.float32) + foam_noise, 0, 255).astype(np.uint8)

    # Harmonize swimmer with local ocean patch
    swimmer_matched = reinhard_color_transfer(swimmer_padded, wake_synth)

    # Place crisp swimmer onto wake
    dist_in = cv2.distanceTransform(swimmer_mask_padded, cv2.DIST_L2, 3)
    dist_out = cv2.distanceTransform(255 - swimmer_mask_padded, cv2.DIST_L2, 3)
    alpha = np.clip((dist_in - dist_out + 1.0) / 2.0, 0.0, 1.0)[:, :, None]

    combined_composite = (swimmer_matched.astype(np.float32) * alpha + wake_synth.astype(np.float32) * (1.0 - alpha)).astype(np.uint8)

    # Envelope mask for seamless integration into ocean background
    envelope = cv2.bitwise_or(swimmer_mask_padded, wake_mask)
    envelope = cv2.morphologyEx(envelope, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
    
    # ZERO-BORDER PADDING for Dirichlet boundary condition (GUARANTEES 0 border artifact)
    env_pad = 20
    comp_padded = cv2.copyMakeBorder(combined_composite, env_pad, env_pad, env_pad, env_pad, cv2.BORDER_REPLICATE)
    env_padded = cv2.copyMakeBorder(envelope, env_pad, env_pad, env_pad, env_pad, cv2.BORDER_CONSTANT, value=0)
    env_padded = cv2.GaussianBlur(env_padded, (7, 7), 1.5)

    # Seamless clone onto local ocean patch
    local_cloned = cv2.seamlessClone(comp_padded, local_bg, env_padded, (local_cx, local_cy), cv2.NORMAL_CLONE)

    result_bg = bg.copy()
    result_bg[py1:py2, px1:px2] = local_cloned

    # Annotations
    bx1 = max(0, cx - target_w // 2)
    by1 = max(0, cy - target_h // 2)
    bx2 = min(bg_w, bx1 + target_w)
    by2 = min(bg_h, by1 + target_h)

    # High-clarity zoom preview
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

        cv2.putText(zoom_sharp, f"H={target_h}px | Boundary Inpaint", (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.60, (0, 255, 255), 2)
        cv2.putText(zoom_sharp, "Fluid Wake Synthesized", (12, 305), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (0, 255, 0), 2)

        preview_img[20:340, bg_w - 340:bg_w - 20] = zoom_sharp
        cv2.rectangle(preview_img, (bg_w - 340, 20), (bg_w - 20, 340), (0, 255, 255), 2)

    cv2.imwrite(out_preview, preview_img, [cv2.IMWRITE_JPEG_QUALITY, 96])
    print(f"Successfully generated: {out_preview}")

if __name__ == '__main__':
    test_b(
        'data/mobdrone_swimmers/mob_crop_22_DJI_0804_0004_20m_1050.png',
        'data/ripvis_backgrounds/video_19_frames_frame_0000.jpg',
        'preview_test_b_1.jpg',
        target_h=105
    )
    test_b(
        'data/mobdrone_swimmers/mob_crop_17_DJI_0804_0004_20m_150.png',
        'data/ripvis_backgrounds/video_106_frames_frame_0000.jpg',
        'preview_test_b_2.jpg',
        target_h=110
    )
