"""
Generates the complete set of photorealistic preview images for both Approach A and Approach B.
Directly matches the validated 'preview_fast_crisp_1 & 2' pipeline with the distortion fix:
1. High-sharpness real swimmer crops from MOBDrone.
2. Resolution calibrated to ~100-115px (matching 20m drone altitude GSD).
3. Reinhard LAB color distribution matching to destination ocean water.
4. Source water ripple suppression (eliminates all speckled noise and distortion near the person).
5. Seamless Poisson integration (NORMAL_CLONE) with 3px anti-aliased contact.
6. Hydrodynamic trailing wake synthesis for Approach B.
7. High-definition 320x320 zoom preview inset in the top-right corner.
"""

from pathlib import Path
import random
import json
import cv2
import numpy as np

PROJECT_ROOT = Path("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark")
DATA_DIR = PROJECT_ROOT / "data"
SWIMMERS_DIR = DATA_DIR / "mobdrone_swimmers"
BACKGROUNDS_DIR = DATA_DIR / "ripvis_backgrounds"

STUDENT_1_OUTPUTS = PROJECT_ROOT / "student_1_physics_compositing" / "outputs"
STUDENT_2_OUTPUTS = PROJECT_ROOT / "student_2_controlled_diffusion" / "outputs"

def reinhard_color_transfer(source_bgr: np.ndarray, target_bgr: np.ndarray) -> np.ndarray:
    s_lab = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    t_lab = cv2.cvtColor(target_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    s_mean, s_std = np.mean(s_lab, axis=(0, 1)), np.std(s_lab, axis=(0, 1)) + 1e-4
    t_mean, t_std = np.mean(t_lab, axis=(0, 1)), np.std(t_lab, axis=(0, 1)) + 1e-4
    res_lab = (s_lab - s_mean) * (t_std / s_std) + t_mean
    res_lab = np.clip(res_lab, 0, 255).astype(np.uint8)
    return cv2.cvtColor(res_lab, cv2.COLOR_LAB2BGR)

def sample_open_water(bg_bgr: np.ndarray, target_w: int, target_h: int):
    bg_h, bg_w = bg_bgr.shape[:2]
    b_ch, g_ch, r_ch = cv2.split(bg_bgr)
    
    # Open water: blue/green dominance over red, moderate brightness, reject bright white foam & sand
    is_ocean = (
        (b_ch.astype(int) > r_ch.astype(int) + 8) &
        (g_ch.astype(int) > r_ch.astype(int) + 5) &
        (r_ch.astype(int) < 165) &
        (b_ch.astype(int) > 30) &
        ~((r_ch > 205) & (g_ch > 205) & (b_ch > 205))
    )
    ocean_mask = cv2.morphologyEx(is_ocean.astype(np.uint8), cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 25)))
    
    margin_x = max(160, target_w + 40)
    margin_y = max(160, target_h + 40)
    ocean_mask[:margin_y, :] = 0
    ocean_mask[bg_h - margin_y:, :] = 0
    ocean_mask[:, :margin_x] = 0
    ocean_mask[:, bg_w - margin_x:] = 0
    ocean_mask[:380, bg_w - 380:] = 0 # keep top-right clear for zoom inset

    y_idx, x_idx = np.where(ocean_mask > 0)
    if len(y_idx) > 0:
        pick = np.random.randint(0, len(y_idx))
        return int(x_idx[pick]), int(y_idx[pick])
    return int(bg_w * 0.55), int(bg_h * 0.50)

def synthesize_sample(
    crop_path: Path,
    bg_path: Path,
    target_h: int = 110,
    add_wake: bool = False
):
    crop = cv2.imread(str(crop_path))
    bg = cv2.imread(str(bg_path))
    bg_h, bg_w = bg.shape[:2]

    # 1. Edge-preserving unsharp masking prior
    blur = cv2.GaussianBlur(crop, (0, 0), 1.0)
    crop_sharp = cv2.addWeighted(crop, 1.30, blur, -0.30, 0)

    # 2. Aspect-scaled resizing
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)

    # 3. Extract Swimmer Body Mask (Tight and distortion-free)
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

    # Skin, wetsuit, body criteria; reject high-brightness white wave flecks
    is_skin = (r > b + 4) & (r > g - 4) & (val > 38)
    is_wetsuit = (val < 52)
    is_bubble = (val > 140) & (sat < 40)
    is_body = (dist > 1.55) & (~is_bubble)

    mask = (is_skin | is_wetsuit | is_body).astype(np.uint8) * 255

    # Elliptical weighting guide
    y_g, x_g = np.mgrid[:h, :w]
    cy_m, cx_m = h / 2.0, w / 2.0
    ellip = ((x_g - cx_m)/(w * 0.46))**2 + ((y_g - cy_m)/(h * 0.46))**2 <= 1.0
    mask = cv2.bitwise_and(mask, (ellip.astype(np.uint8) * 255))

    # Morphological cleaning (3x3 open, 5x5 close) - tight to body, no bridging to outside water
    k3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    k5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k3)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k5)

    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        keep = np.zeros_like(mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.12:
                keep[labels == i] = 255
        mask = keep

    # CRITICAL DISTORTION FIX: Smooth source water outside the swimmer body!
    water_bg_smooth = cv2.GaussianBlur(crop_resized, (15, 15), 5.0)
    swimmer_soft = cv2.GaussianBlur(mask, (3, 3), 0.8).astype(np.float32) / 255.0
    crop_cleaned = (
        crop_resized.astype(np.float32) * swimmer_soft[..., None] +
        water_bg_smooth.astype(np.float32) * (1.0 - swimmer_soft[..., None])
    ).astype(np.uint8)

    # Pad
    pad = 28
    crop_padded = cv2.copyMakeBorder(crop_cleaned, pad, pad, pad, pad, cv2.BORDER_REPLICATE)

    # 3px anti-aliasing dilation
    mask_dilated = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    mask_padded = cv2.copyMakeBorder(mask_dilated, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    mask_padded = cv2.GaussianBlur(mask_padded, (5, 5), 1.2)

    # Sample open water location
    cx, cy = sample_open_water(bg, target_w, target_h)

    pw, ph = crop_padded.shape[1], crop_padded.shape[0]
    extra_m = 25
    px1 = max(0, cx - pw // 2 - extra_m)
    py1 = max(0, cy - ph // 2 - extra_m)
    px2 = min(bg_w, px1 + pw + 2 * extra_m)
    py2 = min(bg_h, py1 + ph + 2 * extra_m)

    local_bg = bg[py1:py2, px1:px2].copy()
    local_cx = cx - px1
    local_cy = cy - py1

    # Reinhard color transfer
    crop_matched = reinhard_color_transfer(crop_padded, local_bg)

    # Seamless clone
    local_cloned = cv2.seamlessClone(crop_matched, local_bg, mask_padded, (local_cx, local_cy), cv2.NORMAL_CLONE)

    # Optional: Hydrodynamic Trailing Wake for Approach B
    if add_wake:
        patch_h, patch_w = local_bg.shape[:2]
        comp_f = local_cloned.astype(np.float32)
        wake_layer = np.zeros((patch_h, patch_w), dtype=np.float32)
        
        feet_start = local_cy + int(target_h * 0.15)
        wake_end = min(patch_h - 2, feet_start + int(target_h * 0.35))
        
        for i in range(feet_start, wake_end):
            progress = (i - feet_start) / float(wake_end - feet_start + 1)
            spread = int(progress * target_w * 0.28)
            wx1 = max(0, local_cx - spread - 2)
            wx2 = min(patch_w, local_cx + spread + 2)
            decay = (1.0 - progress) * 0.35
            wake_layer[i, wx1:wx2] = np.maximum(wake_layer[i, wx1:wx2], decay)

        if np.max(wake_layer) > 0:
            noise = np.random.uniform(0.70, 1.0, (patch_h, patch_w))
            wake_smooth = cv2.GaussianBlur(wake_layer * noise, (7, 7), 1.2)
            wake_alpha = wake_smooth[:, :, None]
            froth_color = np.array([238, 246, 255], dtype=np.float32)
            comp_f = comp_f * (1.0 - wake_alpha) + froth_color * wake_alpha
            local_cloned = np.clip(comp_f, 0, 255).astype(np.uint8)

    composite_img = bg.copy()
    composite_img[py1:py2, px1:px2] = local_cloned

    # Bbox
    bx1 = max(0, cx - target_w // 2)
    by1 = max(0, cy - target_h // 2)
    bx2 = min(bg_w, bx1 + target_w)
    by2 = min(bg_h, by1 + target_h)

    # 320x320 Zoom Preview
    z_pad = int(target_h * 0.70)
    zx1, zy1 = max(0, cx - z_pad), max(0, cy - z_pad)
    zx2, zy2 = min(bg_w, cx + z_pad), min(bg_h, cy + z_pad)
    zoom_raw = composite_img[zy1:zy2, zx1:zx2]

    preview_img = composite_img.copy()
    cv2.rectangle(preview_img, (bx1, by1), (bx2, by2), (0, 255, 0), 2)

    if zoom_raw.size > 0:
        zoom_320 = cv2.resize(zoom_raw, (320, 320), interpolation=cv2.INTER_LANCZOS4)
        blur_z = cv2.GaussianBlur(zoom_320, (0, 0), 1.0)
        zoom_sharp = cv2.addWeighted(zoom_320, 1.25, blur_z, -0.25, 0)

        label_mode = "Hydrodynamic Wake Inpaint" if add_wake else "Clean Optical Poisson"
        cv2.putText(zoom_sharp, f"H={target_h}px | {label_mode}", (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 255, 255), 2)
        cv2.putText(zoom_sharp, "Submerged Ocean Ground Truth", (12, 305), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (0, 255, 0), 2)

        preview_img[20:340, bg_w - 340:bg_w - 20] = zoom_sharp
        cv2.rectangle(preview_img, (bg_w - 340, 20), (bg_w - 20, 340), (0, 255, 255), 2)

    return composite_img, preview_img, (bx1, by1, bx2, by2)

def generate_all_samples():
    random.seed(42)
    np.random.seed(42)

    # Curated sharpest swimmers from MOBDrone
    curated_swimmers = [
        SWIMMERS_DIR / "mob_crop_22_DJI_0804_0004_20m_1050.png",
        SWIMMERS_DIR / "mob_crop_17_DJI_0804_0004_20m_150.png",
        SWIMMERS_DIR / "mob_crop_12_DJI_0804_0004_20m_90.png",
        SWIMMERS_DIR / "mob_crop_23_DJI_0804_0004_20m_1110.png",
        SWIMMERS_DIR / "mob_crop_25_DJI_0804_0004_20m_1140.png",
        SWIMMERS_DIR / "mob_crop_14_DJI_0804_0004_20m_120.png",
        SWIMMERS_DIR / "mob_crop_19_DJI_0804_0004_20m_180.png",
        SWIMMERS_DIR / "mob_crop_95_DJI_0915_0012_30m_870.png",
        SWIMMERS_DIR / "mob_crop_89_DJI_0915_0012_30m_300.png",
        SWIMMERS_DIR / "mob_crop_94_DJI_0915_0012_30m_840.png",
    ]

    # Verified clean ocean backgrounds that exist on disk
    curated_backgrounds = [
        BACKGROUNDS_DIR / "video_19_frames_frame_0000.jpg",
        BACKGROUNDS_DIR / "video_106_frames_frame_0000.jpg",
        BACKGROUNDS_DIR / "video_91_frames_frame_0000.jpg",
        BACKGROUNDS_DIR / "video_22_frames_frame_0000.jpg",
        BACKGROUNDS_DIR / "video_24_frames_frame_0000.jpg",
        BACKGROUNDS_DIR / "video_7_frames_frame_0000.jpg",
        BACKGROUNDS_DIR / "video_90_frames_frame_0000.jpg",
        BACKGROUNDS_DIR / "video_94_frames_frame_0000.jpg",
        BACKGROUNDS_DIR / "video_19_frames_frame_0024.jpg",
        BACKGROUNDS_DIR / "video_106_frames_frame_0024.jpg",
    ]

    # 1. Generate Approach A (Physics Poisson)
    a_img_dir = STUDENT_1_OUTPUTS / "images"
    a_lbl_dir = STUDENT_1_OUTPUTS / "labels"
    a_prev_dir = STUDENT_1_OUTPUTS / "previews"
    a_img_dir.mkdir(parents=True, exist_ok=True)
    a_lbl_dir.mkdir(parents=True, exist_ok=True)
    a_prev_dir.mkdir(parents=True, exist_ok=True)

    print("[Synthesis] Generating 10 Approach A samples...")
    for idx in range(10):
        swimmer_crop = curated_swimmers[idx % len(curated_swimmers)]
        bg_file = curated_backgrounds[idx % len(curated_backgrounds)]
        target_h = random.choice([100, 105, 110, 115])

        comp, prev, bbox = synthesize_sample(swimmer_crop, bg_file, target_h=target_h, add_wake=False)
        
        sample_name = f"approach_a_{idx:05d}"
        cv2.imwrite(str(a_img_dir / f"{sample_name}.jpg"), comp, [cv2.IMWRITE_JPEG_QUALITY, 96])
        cv2.imwrite(str(a_prev_dir / f"{sample_name}_preview.jpg"), prev, [cv2.IMWRITE_JPEG_QUALITY, 96])

        # YOLO label
        bg_h, bg_w = comp.shape[:2]
        bx1, by1, bx2, by2 = bbox
        xc = ((bx1 + bx2) / 2.0) / bg_w
        yc = ((by1 + by2) / 2.0) / bg_h
        bw = (bx2 - bx1) / bg_w
        bh = (by2 - by1) / bg_h
        with open(a_lbl_dir / f"{sample_name}.txt", "w") as lf:
            lf.write(f"0 {xc:.6f} {yc:.6f} {bw:.6f} {bh:.6f}\n")
        print(f"Generated {sample_name}")

    # 2. Generate Approach B (Boundary Inpaint & Wake)
    b_img_dir = STUDENT_2_OUTPUTS / "images"
    b_lbl_dir = STUDENT_2_OUTPUTS / "labels"
    b_prev_dir = STUDENT_2_OUTPUTS / "previews"
    b_img_dir.mkdir(parents=True, exist_ok=True)
    b_lbl_dir.mkdir(parents=True, exist_ok=True)
    b_prev_dir.mkdir(parents=True, exist_ok=True)

    print("[Synthesis] Generating 10 Approach B samples...")
    for idx in range(10):
        swimmer_crop = curated_swimmers[idx % len(curated_swimmers)]
        bg_file = curated_backgrounds[(idx + 2) % len(curated_backgrounds)]
        target_h = random.choice([100, 105, 110, 115])

        comp, prev, bbox = synthesize_sample(swimmer_crop, bg_file, target_h=target_h, add_wake=True)
        
        sample_name = f"approach_b_{idx:05d}"
        cv2.imwrite(str(b_img_dir / f"{sample_name}.jpg"), comp, [cv2.IMWRITE_JPEG_QUALITY, 96])
        cv2.imwrite(str(b_prev_dir / f"{sample_name}_preview.jpg"), prev, [cv2.IMWRITE_JPEG_QUALITY, 96])

        # YOLO label
        bg_h, bg_w = comp.shape[:2]
        bx1, by1, bx2, by2 = bbox
        xc = ((bx1 + bx2) / 2.0) / bg_w
        yc = ((by1 + by2) / 2.0) / bg_h
        bw = (bx2 - bx1) / bg_w
        bh = (by2 - by1) / bg_h
        with open(b_lbl_dir / f"{sample_name}.txt", "w") as lf:
            lf.write(f"0 {xc:.6f} {yc:.6f} {bw:.6f} {bh:.6f}\n")
        print(f"Generated {sample_name}")

    print("[Synthesis] Successfully regenerated all 20 preview images matching preview_fast_crisp_1 & 2!")

if __name__ == '__main__':
    generate_all_samples()
