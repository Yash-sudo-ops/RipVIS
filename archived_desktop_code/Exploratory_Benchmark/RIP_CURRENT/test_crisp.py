import cv2
import numpy as np
import math

def enhance_clarity_prior(crop_bgr: np.ndarray) -> np.ndarray:
    """Pre-sharpens the swimmer crop so high-frequency anatomical features survive GSD downscaling."""
    # 1. Laplacian edge boost
    lap = cv2.Laplacian(crop_bgr, cv2.CV_64F)
    lap = np.clip(lap, -40, 40).astype(np.float32)
    boosted = np.clip(crop_bgr.astype(np.float32) - 0.40 * lap, 0, 255).astype(np.uint8)

    # 2. Local contrast enhancement (CLAHE on L channel)
    lab = cv2.cvtColor(boosted, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(4, 4))
    l_clahe = clahe.apply(l)
    enhanced = cv2.cvtColor(cv2.merge((l_clahe, a, b)), cv2.COLOR_LAB2BGR)

    return enhanced

def extract_crisp_human_matte(crop_bgr: np.ndarray) -> np.ndarray:
    """Extracts a razor-sharp alpha matte without fuzzy pixel bleeding."""
    h, w = crop_bgr.shape[:2]
    crop_lab = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2LAB)
    crop_rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB).astype(np.float32)
    crop_hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)

    # Border water sample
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
    color_dist = np.sqrt(np.sum(((crop_lab.astype(np.float32) - bg_med) / bg_std) ** 2, axis=2))

    r, g, b = crop_rgb[..., 0], crop_rgb[..., 1], crop_rgb[..., 2]
    sat, val = crop_hsv[..., 1], crop_hsv[..., 2]

    # Human skin & gear
    is_skin = (r > b + 4) & (r > g - 14) & (sat > 14) & (val > 30)
    is_gear = ((val < 48) | (val > 210)) & (color_dist > 1.3)
    is_body = color_dist > 1.75

    # Center mask
    y_grid, x_grid = np.mgrid[:h, :w]
    cy, cx = h / 2.0, w / 2.0
    center_mask = ((x_grid - cx) / (w * 0.46)) ** 2 + ((y_grid - cy) / (h * 0.46)) ** 2 <= 1.0

    fg = (is_skin | is_gear | is_body) & center_mask
    mask = fg.astype(np.uint8) * 255

    # Morphological clean
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)

    # Connected component
    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        largest = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
        mask = np.where(labels == largest, 255, 0).astype(np.uint8)

    # Tight anti-aliasing (feather only 1 pixel border, preserving crisp core)
    dist_in = cv2.distanceTransform(mask, cv2.DIST_L2, 3)
    dist_out = cv2.distanceTransform(255 - mask, cv2.DIST_L2, 3)
    alpha = np.clip((dist_in - dist_out + 1.0) / 2.0, 0.0, 1.0)
    return alpha

def realistic_crisp_composite(crop_bgr, bg_bgr, cx, cy, target_h=48):
    # 1. Pre-sharpen crop before downscale
    enhanced_crop = enhance_clarity_prior(crop_bgr)

    crop_h, crop_w = enhanced_crop.shape[:2]
    aspect = crop_w / max(1, crop_h)
    target_w = max(14, int(target_h * aspect))

    # Lanczos downscale to preserve razor-sharp edges
    swimmer_small = cv2.resize(enhanced_crop, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
    alpha_small = extract_crisp_human_matte(swimmer_small)

    bg_h, bg_w = bg_bgr.shape[:2]
    x1 = cx - target_w // 2
    y1 = cy - target_h // 2
    x2 = x1 + target_w
    y2 = y1 + target_h

    bg_patch = bg_bgr[y1:y2, x1:x2].astype(np.float32)
    swimmer_f = swimmer_small.astype(np.float32)

    # 2. Physics-Grounded Submersion (Emergent top 30% crisp & bright, lower 70% depth-attenuated)
    emergent_line = int(target_h * 0.30)
    water_mean = np.mean(bg_patch, axis=(0, 1))

    for y in range(target_h):
        if y >= emergent_line:
            norm_d = (y - emergent_line) / float(target_h - emergent_line)
            # Gentle depth decay so the body remains clear and realistic (NOT a blurry smudge)
            decay_r = math.exp(-0.85 * norm_d)
            decay_g = math.exp(-0.25 * norm_d)
            decay_b = math.exp(-0.10 * norm_d)

            swimmer_f[y, :, 2] = swimmer_f[y, :, 2] * decay_r + water_mean[2] * (1.0 - decay_r)
            swimmer_f[y, :, 1] = swimmer_f[y, :, 1] * decay_g + water_mean[1] * (1.0 - decay_g)
            swimmer_f[y, :, 0] = swimmer_f[y, :, 0] * decay_b + water_mean[0] * (1.0 - decay_b)
        else:
            # Emergent anatomy: enhance specular pop on wet hair/skin
            swimmer_f[y, :, :] = np.clip(swimmer_f[y, :, :] * 1.08, 0, 255)

    # 3. Dynamic Water Surface Foam / Meniscus (Fluid Interaction)
    # Generate tiny, realistic foam crest around the emergent head and arms
    alpha_core = (alpha_small > 0.6).astype(np.uint8)
    dilated_meniscus = cv2.dilate(alpha_core, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    meniscus_ring = cv2.bitwise_and(dilated_meniscus, cv2.bitwise_not(alpha_core))
    meniscus_ring[emergent_line+4:] = 0  # Foam only exists at the water surface boundary!

    foam_color = np.array([245, 250, 255], dtype=np.float32)  # Whitewater foam
    foam_alpha = (meniscus_ring.astype(np.float32) * 0.70)[:, :, None]

    # 4. Composite
    alpha_3d = alpha_small[:, :, None]
    composite_patch = swimmer_f * alpha_3d + bg_patch * (1.0 - alpha_3d)
    # Add surface meniscus foam
    composite_patch = composite_patch * (1.0 - foam_alpha) + foam_color * foam_alpha

    result = bg_bgr.copy()
    result[y1:y2, x1:x2] = np.clip(composite_patch, 0, 255).astype(np.uint8)

    # High-clarity zoom inset (200x200 patch with subtle unsharp sharpening)
    crop_zoom = result[max(0, y1-30):min(bg_h, y2+30), max(0, x1-30):min(bg_w, x2+30)]
    zoom_sharp = cv2.resize(crop_zoom, (300, 300), interpolation=cv2.INTER_LANCZOS4)
    
    # Unsharp mask on zoom preview to keep it crisp
    blur = cv2.GaussianBlur(zoom_sharp, (0, 0), 1.0)
    zoom_sharp = cv2.addWeighted(zoom_sharp, 1.45, blur, -0.45, 0)

    cv2.imwrite('/home/cvl_project_ss26_dumitriu/Desktop/test_crisp_swimmer_zoom.jpg', zoom_sharp)
    print("SUCCESS! Generated test_crisp_swimmer_zoom.jpg")

if __name__ == '__main__':
    crop = cv2.imread('/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/mobdrone_swimmers/mob_crop_11_DJI_0804_0004_20m_60.png')
    bg = cv2.imread('/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/ripvis_backgrounds/video_106_frames_frame_0000.jpg')
    realistic_crisp_composite(crop, bg, cx=960, cy=540, target_h=52)
