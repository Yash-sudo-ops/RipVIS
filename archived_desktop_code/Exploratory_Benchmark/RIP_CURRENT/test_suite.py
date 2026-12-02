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

def test_blend(crop_path, bg_path, cx, cy, target_h=105, is_approach_b=False):
    crop = cv2.imread(str(crop_path))
    bg = cv2.imread(str(bg_path))
    bg_h, bg_w = bg.shape[:2]

    # 1. Edge-preserving pre-sharpening
    blur = cv2.GaussianBlur(crop, (0, 0), 1.0)
    crop_sharp = cv2.addWeighted(crop, 1.35, blur, -0.35, 0)

    # 2. Resizing
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(26, int(target_h * aspect))
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)

    # 3. Clean solid silhouette mask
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

    r, g, b = crop_resized[..., 2].astype(float), crop_resized[..., 1].astype(float), crop_resized[..., 0].astype(float)
    val = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2HSV)[..., 2]

    is_skin = (r > b + 4) & (r > g - 4) & (val > 38)
    is_wetsuit = (val < 50)
    is_white_suit = (r > 140) & (g > 140) & (b > 140) & (dist > 1.3)
    is_body = (dist > 1.45)

    mask = (is_skin | is_wetsuit | is_white_suit | is_body).astype(np.uint8) * 255

    # Elliptical guide
    y_g, x_g = np.mgrid[:h, :w]
    cy_m, cx_m = h / 2.0, w / 2.0
    ellip = ((x_g - cx_m)/(w * 0.47))**2 + ((y_g - cy_m)/(h * 0.47))**2 <= 1.0
    mask = cv2.bitwise_and(mask, (ellip.astype(np.uint8) * 255))

    # Clean morphology
    k3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    k7 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k3)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k7)

    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        keep = np.zeros_like(mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.12:
                keep[labels == i] = 255
        mask = keep

    # Distortion Fix: smooth the source water around the swimmer
    water_bg_smooth = cv2.GaussianBlur(crop_resized, (21, 21), 6.0)
    swimmer_soft = cv2.GaussianBlur(mask, (3, 3), 0.8).astype(np.float32) / 255.0
    crop_cleaned = (
        crop_resized.astype(np.float32) * swimmer_soft[..., None] +
        water_bg_smooth.astype(np.float32) * (1.0 - swimmer_soft[..., None])
    ).astype(np.uint8)

    pad = 28
    crop_padded = cv2.copyMakeBorder(crop_cleaned, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    mask_dilated = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    mask_padded = cv2.copyMakeBorder(mask_dilated, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    mask_padded = cv2.GaussianBlur(mask_padded, (5, 5), 1.2)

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

    if is_approach_b:
        # Subtle organic hydrodynamic wake
        patch_h, patch_w = local_bg.shape[:2]
        comp_f = local_cloned.astype(np.float32)
        wake_layer = np.zeros((patch_h, patch_w), dtype=np.float32)
        feet_start = local_cy + int(target_h * 0.18)
        wake_end = min(patch_h - 2, feet_start + int(target_h * 0.32))
        for i in range(feet_start, wake_end):
            prog = (i - feet_start) / float(wake_end - feet_start + 1)
            spread = int(prog * target_w * 0.25)
            wx1 = max(0, local_cx - spread - 1)
            wx2 = min(patch_w, local_cx + spread + 1)
            wake_layer[i, wx1:wx2] = (1.0 - prog) * 0.28

        if np.max(wake_layer) > 0:
            wake_smooth = cv2.GaussianBlur(wake_layer, (5, 5), 1.0)
            wake_a = wake_smooth[..., None]
            froth = np.array([230, 240, 250], dtype=np.float32)
            comp_f = comp_f * (1.0 - wake_a) + froth * wake_a
            local_cloned = np.clip(comp_f, 0, 255).astype(np.uint8)

    comp = bg.copy()
    comp[py1:py2, px1:px2] = local_cloned

    # Zoom preview
    bx1 = max(0, cx - target_w // 2)
    by1 = max(0, cy - target_h // 2)
    bx2 = min(bg_w, bx1 + target_w)
    by2 = min(bg_h, by1 + target_h)

    z_pad = int(target_h * 0.70)
    zx1, zy1 = max(0, cx - z_pad), max(0, cy - z_pad)
    zx2, zy2 = min(bg_w, cx + z_pad), min(bg_h, cy + z_pad)
    zoom_raw = comp[zy1:zy2, zx1:zx2]

    prev = comp.copy()
    cv2.rectangle(prev, (bx1, by1), (bx2, by2), (0, 255, 0), 2)
    if zoom_raw.size > 0:
        z320 = cv2.resize(zoom_raw, (320, 320), interpolation=cv2.INTER_LANCZOS4)
        bz = cv2.GaussianBlur(z320, (0, 0), 1.0)
        zsharp = cv2.addWeighted(z320, 1.30, bz, -0.30, 0)
        label = "Approach B | Hydrodynamic Wake" if is_approach_b else "Approach A | Crisp Poisson"
        cv2.putText(zsharp, f"H={target_h}px | {label}", (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (0, 255, 255), 2)
        cv2.putText(zsharp, "Submerged Ocean Ground Truth", (10, 305), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (0, 255, 0), 2)
        prev[20:340, bg_w - 340:bg_w - 20] = zsharp
        cv2.rectangle(prev, (bg_w - 340, 20), (bg_w - 20, 340), (0, 255, 255), 2)

    return comp, prev

if __name__ == '__main__':
    # Test 1: mob_crop_22 in video_19 (like preview_fast_crisp_1)
    _, p1 = test_blend(
        'data/mobdrone_swimmers/mob_crop_22_DJI_0804_0004_20m_1050.png',
        'data/ripvis_backgrounds/video_19_frames_frame_0000.jpg',
        cx=740, cy=610, target_h=105, is_approach_b=False
    )
    cv2.imwrite('test_suite_1.jpg', p1)

    # Test 2: mob_crop_17 in video_106 (like preview_fast_crisp_2 fixed)
    _, p2 = test_blend(
        'data/mobdrone_swimmers/mob_crop_17_DJI_0804_0004_20m_150.png',
        'data/ripvis_backgrounds/video_106_frames_frame_0000.jpg',
        cx=1220, cy=580, target_h=110, is_approach_b=False
    )
    cv2.imwrite('test_suite_2.jpg', p2)

    # Test 3: mob_crop_97 in video_91 (calm emerald water at bottom)
    _, p3 = test_blend(
        'data/mobdrone_swimmers/mob_crop_97_DJI_0915_0031_20m_1290.png',
        'data/ripvis_backgrounds/video_91_frames_frame_0000.jpg',
        cx=880, cy=820, target_h=105, is_approach_b=False
    )
    cv2.imwrite('test_suite_3.jpg', p3)

    # Test 4: mob_crop_12 in video_7 (calm dusk teal water)
    _, p4 = test_blend(
        'data/mobdrone_swimmers/mob_crop_12_DJI_0804_0004_20m_90.png',
        'data/ripvis_backgrounds/video_7_frames_frame_0000.jpg',
        cx=950, cy=280, target_h=105, is_approach_b=False
    )
    cv2.imwrite('test_suite_4.jpg', p4)

    # Test 5: Approach B with subtle wake on mob_crop_20 in video_19
    _, p5 = test_blend(
        'data/mobdrone_swimmers/mob_crop_20_DJI_0804_0004_20m_180.png',
        'data/ripvis_backgrounds/video_19_frames_frame_0024.jpg',
        cx=780, cy=550, target_h=105, is_approach_b=True
    )
    cv2.imwrite('test_suite_5.jpg', p5)

    print("Generated 5 test suite previews!")
