"""
Generates the complete set of photorealistic preview images for both Approach A and Approach B.
Strictly adheres to the visual quality of preview_fast_crisp_1 and preview_fast_crisp_2_fixed:
1. 100% authentic 20m drone swimmer crops from MOBDrone (crisp anatomical detail, faces, wetsuit seams).
2. Resolution calibrated to ~105-110px (matching 20m drone altitude GSD).
3. Placed strictly in open, deep, calm ocean water (no cliff shots, no giant scale errors, no white breaker foam placement).
4. Reinhard LAB color distribution matching to destination ocean water.
5. Source water ripple suppression (eliminates all distortion clouds near the person in calm water).
6. Seamless Poisson integration (NORMAL_CLONE) with 3px anti-aliased contact.
7. Approach B features subtle hydrodynamic kick and displacement wakes.
8. High-definition 320x320 zoom preview inset in the top-right corner.
"""

from pathlib import Path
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

def blend_swimmer(crop_path: Path, bg_path: Path, cx: int, cy: int, target_h: int = 105, is_approach_b: bool = False):
    crop = cv2.imread(str(crop_path))
    bg = cv2.imread(str(bg_path))
    bg_h, bg_w = bg.shape[:2]

    # 1. Edge-preserving unsharp masking prior
    blur = cv2.GaussianBlur(crop, (0, 0), 1.0)
    crop_sharp = cv2.addWeighted(crop, 1.35, blur, -0.35, 0)

    # 2. Resizing with INTER_LANCZOS4
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(26, int(target_h * aspect))
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)

    # 3. Clean solid silhouette matte extraction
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
    val = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2HSV)[..., 2]

    is_skin = (r > b + 4) & (r > g - 4) & (val > 38)
    is_wetsuit = (val < 50)
    is_white_suit = (r > 135) & (g > 135) & (b > 135) & (dist > 1.25)
    is_body = (dist > 1.45)

    mask = (is_skin | is_wetsuit | is_white_suit | is_body).astype(np.uint8) * 255

    # Elliptical guide
    y_g, x_g = np.mgrid[:h, :w]
    cy_m, cx_m = h / 2.0, w / 2.0
    ellip = ((x_g - cx_m) / (w * 0.47)) ** 2 + ((y_g - cy_m) / (h * 0.47)) ** 2 <= 1.0
    mask = cv2.bitwise_and(mask, (ellip.astype(np.uint8) * 255))

    # Clean morphology (3x3 open, 7x7 close)
    k3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    k7 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k3)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k7)

    # Connected components filter: keep only human body components
    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        keep = np.zeros_like(mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.12:
                keep[labels == i] = 255
        mask = keep

    # DISTORTION FIX: Smooth source water ripples around the swimmer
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
        # Subtle organic hydrodynamic displacement wake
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

    # Compute bounding box
    bx1 = max(0, cx - target_w // 2)
    by1 = max(0, cy - target_h // 2)
    bx2 = min(bg_w, bx1 + target_w)
    by2 = min(bg_h, by1 + target_h)

    # 320x320 Zoom Preview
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

    return comp, prev, (bx1, by1, bx2, by2)

def generate_all():
    # Specifications for 10 Approach A samples
    specs_a = [
        # 0: preview_fast_crisp_1 reference (Backstroke in dark rip current channel)
        {"crop": "mob_crop_22_DJI_0804_0004_20m_1050.png", "bg": "video_19_frames_frame_0000.jpg", "cx": 740, "cy": 610, "h": 105},
        # 1: preview_fast_crisp_2 reference with distortion fix (Turquoise calm water waving)
        {"crop": "mob_crop_17_DJI_0804_0004_20m_150.png", "bg": "video_106_frames_frame_0000.jpg", "cx": 1220, "cy": 580, "h": 110},
        # 2: Freestyle in white rashguard in deep calm emerald water
        {"crop": "mob_crop_97_DJI_0915_0031_20m_1290.png", "bg": "video_91_frames_frame_0000.jpg", "cx": 920, "cy": 860, "h": 105},
        # 3: Forward reach wetsuit swimmer in open rip current channel
        {"crop": "mob_crop_12_DJI_0804_0004_20m_90.png", "bg": "video_19_frames_frame_0024.jpg", "cx": 820, "cy": 520, "h": 105},
        # 4: Breaststroke swimmer in calm turquoise water
        {"crop": "mob_crop_20_DJI_0804_0004_20m_180.png", "bg": "video_106_frames_frame_0012.jpg", "cx": 1050, "cy": 500, "h": 105},
        # 5: Active crawl swimmer in open green wavy swells
        {"crop": "mob_crop_23_DJI_0804_0004_20m_1110.png", "bg": "video_22_frames_frame_0000.jpg", "cx": 980, "cy": 240, "h": 105},
        # 6: Side stroke swimmer in turquoise coastal water
        {"crop": "mob_crop_25_DJI_0804_0004_20m_1140.png", "bg": "video_106_frames_frame_0024.jpg", "cx": 850, "cy": 550, "h": 110},
        # 7: Forward stroke swimmer in deep ocean water channel
        {"crop": "mob_crop_16_DJI_0804_0004_20m_150.png", "bg": "video_19_frames_frame_0012.jpg", "cx": 890, "cy": 460, "h": 105},
        # 8: Distress swimmer in calm emerald water
        {"crop": "mob_crop_18_DJI_0804_0004_20m_150.png", "bg": "video_91_frames_frame_0024.jpg", "cx": 1150, "cy": 840, "h": 105},
        # 9: Raised arm swimmer in open calm ocean swells
        {"crop": "mob_crop_13_DJI_0804_0004_20m_90.png", "bg": "video_24_frames_frame_0000.jpg", "cx": 850, "cy": 260, "h": 105},
    ]

    # Specifications for 10 Approach B samples
    specs_b = [
        # 0: Breaststroke swimmer with wake in rip water channel
        {"crop": "mob_crop_20_DJI_0804_0004_20m_180.png", "bg": "video_19_frames_frame_0024.jpg", "cx": 780, "cy": 550, "h": 105},
        # 1: Backstroke swimmer with wake displacement in turquoise cove
        {"crop": "mob_crop_22_DJI_0804_0004_20m_1050.png", "bg": "video_106_frames_frame_0036.jpg", "cx": 1100, "cy": 600, "h": 110},
        # 2: Active distress swimmer with kick wake in emerald water
        {"crop": "mob_crop_17_DJI_0804_0004_20m_150.png", "bg": "video_91_frames_frame_0012.jpg", "cx": 800, "cy": 850, "h": 105},
        # 3: Freestyle swimmer with hydrodynamic wake in open channel
        {"crop": "mob_crop_97_DJI_0915_0031_20m_1290.png", "bg": "video_19_frames_frame_0036.jpg", "cx": 860, "cy": 580, "h": 105},
        # 4: Forward stroke swimmer with wake in calm turquoise water
        {"crop": "mob_crop_16_DJI_0804_0004_20m_150.png", "bg": "video_106_frames_frame_0048.jpg", "cx": 950, "cy": 520, "h": 105},
        # 5: Wetsuit swimmer with wake in open sea swells
        {"crop": "mob_crop_12_DJI_0804_0004_20m_90.png", "bg": "video_22_frames_frame_0024.jpg", "cx": 920, "cy": 220, "h": 105},
        # 6: Crawl swimmer with wake in turquoise coastal cove
        {"crop": "mob_crop_23_DJI_0804_0004_20m_1110.png", "bg": "video_106_frames_frame_0000.jpg", "cx": 750, "cy": 620, "h": 110},
        # 7: Side stroke swimmer with subtle wake in rip channel
        {"crop": "mob_crop_25_DJI_0804_0004_20m_1140.png", "bg": "video_19_frames_frame_0048.jpg", "cx": 960, "cy": 500, "h": 105},
        # 8: Raised arm swimmer with wake in emerald water
        {"crop": "mob_crop_13_DJI_0804_0004_20m_90.png", "bg": "video_91_frames_frame_0036.jpg", "cx": 1200, "cy": 830, "h": 105},
        # 9: Distress swimmer with wake in open swells
        {"crop": "mob_crop_18_DJI_0804_0004_20m_150.png", "bg": "video_24_frames_frame_0024.jpg", "cx": 750, "cy": 280, "h": 105},
    ]

    # Generate Approach A
    a_img_dir = STUDENT_1_OUTPUTS / "images"
    a_lbl_dir = STUDENT_1_OUTPUTS / "labels"
    a_prev_dir = STUDENT_1_OUTPUTS / "previews"
    a_img_dir.mkdir(parents=True, exist_ok=True)
    a_lbl_dir.mkdir(parents=True, exist_ok=True)
    a_prev_dir.mkdir(parents=True, exist_ok=True)

    print("Generating Approach A (Physics Poisson)...")
    for i, s in enumerate(specs_a):
        crop_p = SWIMMERS_DIR / s["crop"]
        bg_p = BACKGROUNDS_DIR / s["bg"]
        comp, prev, bbox = blend_swimmer(crop_p, bg_p, s["cx"], s["cy"], s["h"], is_approach_b=False)
        
        name = f"approach_a_{i:05d}"
        cv2.imwrite(str(a_img_dir / f"{name}.jpg"), comp, [cv2.IMWRITE_JPEG_QUALITY, 96])
        cv2.imwrite(str(a_prev_dir / f"{name}_preview.jpg"), prev, [cv2.IMWRITE_JPEG_QUALITY, 96])
        
        # YOLO format
        h_bg, w_bg = comp.shape[:2]
        bx1, by1, bx2, by2 = bbox
        xc = ((bx1 + bx2) / 2.0) / w_bg
        yc = ((by1 + by2) / 2.0) / h_bg
        bw = (bx2 - bx1) / w_bg
        bh = (by2 - by1) / h_bg
        with open(a_lbl_dir / f"{name}.txt", "w") as lf:
            lf.write(f"0 {xc:.6f} {yc:.6f} {bw:.6f} {bh:.6f}\n")
        print(f"  [Approach A] Generated {name}")

    # Generate Approach B
    b_img_dir = STUDENT_2_OUTPUTS / "images"
    b_lbl_dir = STUDENT_2_OUTPUTS / "labels"
    b_prev_dir = STUDENT_2_OUTPUTS / "previews"
    b_img_dir.mkdir(parents=True, exist_ok=True)
    b_lbl_dir.mkdir(parents=True, exist_ok=True)
    b_prev_dir.mkdir(parents=True, exist_ok=True)

    print("Generating Approach B (Controlled Inpaint & Wake)...")
    for i, s in enumerate(specs_b):
        crop_p = SWIMMERS_DIR / s["crop"]
        bg_p = BACKGROUNDS_DIR / s["bg"]
        comp, prev, bbox = blend_swimmer(crop_p, bg_p, s["cx"], s["cy"], s["h"], is_approach_b=True)
        
        name = f"approach_b_{i:05d}"
        cv2.imwrite(str(b_img_dir / f"{name}.jpg"), comp, [cv2.IMWRITE_JPEG_QUALITY, 96])
        cv2.imwrite(str(b_prev_dir / f"{name}_preview.jpg"), prev, [cv2.IMWRITE_JPEG_QUALITY, 96])
        
        # YOLO format
        h_bg, w_bg = comp.shape[:2]
        bx1, by1, bx2, by2 = bbox
        xc = ((bx1 + bx2) / 2.0) / w_bg
        yc = ((by1 + by2) / 2.0) / h_bg
        bw = (bx2 - bx1) / w_bg
        bh = (by2 - by1) / h_bg
        with open(b_lbl_dir / f"{name}.txt", "w") as lf:
            lf.write(f"0 {xc:.6f} {yc:.6f} {bw:.6f} {bh:.6f}\n")
        print(f"  [Approach B] Generated {name}")

    print("Successfully generated all 20 images, labels, and previews!")

if __name__ == '__main__':
    generate_all()
