import cv2
import numpy as np
import math

def extract_clean_human_matte(crop_bgr: np.ndarray) -> np.ndarray:
    h, w = crop_bgr.shape[:2]
    crop_lab = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2LAB)
    crop_hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    crop_rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB).astype(np.float32)

    # Sample border pixels (ambient water of the source crop)
    pad_x = max(2, int(w * 0.10))
    pad_y = max(2, int(h * 0.10))
    border = np.concatenate([
        crop_lab[:pad_y, :].reshape(-1, 3),
        crop_lab[-pad_y:, :].reshape(-1, 3),
        crop_lab[:, :pad_x].reshape(-1, 3),
        crop_lab[:, -pad_x:].reshape(-1, 3),
    ], axis=0)

    bg_med = np.median(border, axis=0)
    bg_std = np.std(border, axis=0) + 1e-3

    # Color distance from border water
    diff = crop_lab.astype(np.float32) - bg_med
    color_dist = np.sqrt(np.sum((diff / bg_std) ** 2, axis=2))

    # Human feature detectors
    r, g, b = crop_rgb[..., 0], crop_rgb[..., 1], crop_rgb[..., 2]
    sat, val = crop_hsv[..., 1], crop_hsv[..., 2]

    is_skin = (r > b + 5) & (r > g - 12) & (sat > 15) & (val > 35)
    is_dark_suit = (val < 45) & (color_dist > 1.2)
    is_distinct = color_dist > 1.8

    # Spatial center mask (human is centered in crop)
    y_grid, x_grid = np.mgrid[:h, :w]
    cy, cx = h / 2.0, w / 2.0
    r_norm = np.sqrt(((x_grid - cx) / (w * 0.46)) ** 2 + ((y_grid - cy) / (h * 0.46)) ** 2)
    center_mask = r_norm <= 1.0

    fg_candidate = (is_skin | is_dark_suit | is_distinct) & center_mask
    mask = fg_candidate.astype(np.uint8) * 255

    # Clean morphological filtering
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

    # Keep largest connected component (the person)
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num_labels > 1:
        largest_idx = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
        mask = np.where(labels == largest_idx, 255, 0).astype(np.uint8)

    # Soft sub-pixel feathering
    alpha = cv2.GaussianBlur(mask, (3, 3), 0.6).astype(np.float32) / 255.0
    return alpha

def test_composite():
    crop = cv2.imread('/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/mobdrone_swimmers/mob_crop_11_DJI_0804_0004_20m_60.png')
    bg = cv2.imread('/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/ripvis_backgrounds/video_106_frames_video_106_frame_0000.jpg')

    # Target scale: 42px height
    target_h = 42
    aspect = crop.shape[1] / crop.shape[0]
    target_w = int(target_h * aspect)

    swimmer_small = cv2.resize(crop, (target_w, target_h), interpolation=cv2.INTER_AREA)
    alpha_small = extract_clean_human_matte(swimmer_small)

    cx, cy = 960, 540
    x1, y1 = cx - target_w // 2, cy - target_h // 2
    x2, y2 = x1 + target_w, y1 + target_h

    bg_patch = bg[y1:y2, x1:x2].astype(np.float32)
    swimmer_float = swimmer_small.astype(np.float32)

    # Apply Beer-Lambert only to swimmer
    emergent_line = int(target_h * 0.25)
    water_mean = np.mean(bg_patch, axis=(0, 1))

    for y in range(target_h):
        if y >= emergent_line:
            norm_d = (y - emergent_line) / float(target_h - emergent_line)
            decay_r = math.exp(-1.4 * norm_d)
            decay_g = math.exp(-0.4 * norm_d)
            decay_b = math.exp(-0.2 * norm_d)
            swimmer_float[y, :, 2] = swimmer_float[y, :, 2] * decay_r + water_mean[2] * (1 - decay_r)
            swimmer_float[y, :, 1] = swimmer_float[y, :, 1] * decay_g + water_mean[1] * (1 - decay_g)
            swimmer_float[y, :, 0] = swimmer_float[y, :, 0] * decay_b + water_mean[0] * (1 - decay_b)

    alpha_3d = alpha_small[:, :, None]
    composite_patch = swimmer_float * alpha_3d + bg_patch * (1.0 - alpha_3d)

    out = bg.copy()
    out[y1:y2, x1:x2] = composite_patch.astype(np.uint8)

    # Save zoom
    zoom = cv2.resize(out[y1-30:y2+30, x1-30:x2+30], (300, 300), interpolation=cv2.INTER_LANCZOS4)
    cv2.imwrite('/home/cvl_project_ss26_dumitriu/Desktop/test_clean_composite_zoom.jpg', zoom)
    print("Test composite zoom saved successfully!")

test_composite()
