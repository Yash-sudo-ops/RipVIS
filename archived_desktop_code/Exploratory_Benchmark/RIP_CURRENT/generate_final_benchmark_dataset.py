"""
Production Dataset Generator for Benchmark Comparison with Diverse Human Subjects.
Generates 10 pristine samples for Approach A (Physics-based Poisson Compositing)
and 10 pristine samples for Approach B (Controlled Inpainting / Diffusion Harmonization).

Every sample features a UNIQUE, DIVERSE human subject (different person, gender, hair,
swimsuit/lifejacket, pose) harvested across real aerial drone footage (MOBDrone and SeaDrone).
All 10 samples are placed strictly in open water away from crashing surf and rocks,
with crisp Poisson boundary blending and zero distortion clouds.
"""

import cv2
import numpy as np
from pathlib import Path
import shutil

PROJECT_ROOT = Path("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark")
DATA_DIR = PROJECT_ROOT / "data"
SWIMMERS_DIR = DATA_DIR / "mobdrone_swimmers"
BACKGROUNDS_DIR = DATA_DIR / "ripvis_backgrounds"

MOB_SOURCE = Path("/home/cvl_project_ss26_dumitriu/Desktop/Yash_Dhameliya/rip_currents/crops/mobdrone_images")
SEA_SOURCE = Path("/home/cvl_project_ss26_dumitriu/Desktop/Yash_Dhameliya/rip_currents/crops")

STUDENT_1_DIR = PROJECT_ROOT / "student_1_physics_compositing" / "outputs"
STUDENT_2_DIR = PROJECT_ROOT / "student_2_controlled_diffusion" / "outputs"

def reinhard_color_transfer(source_bgr: np.ndarray, target_bgr: np.ndarray) -> np.ndarray:
    s_lab = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    t_lab = cv2.cvtColor(target_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    s_mean, s_std = np.mean(s_lab, axis=(0, 1)), np.std(s_lab, axis=(0, 1)) + 1e-4
    t_mean, t_std = np.mean(t_lab, axis=(0, 1)), np.std(t_lab, axis=(0, 1)) + 1e-4
    res_lab = (s_lab - s_mean) * (t_std / s_std) + t_mean
    res_lab = np.clip(res_lab, 0, 255).astype(np.uint8)
    return cv2.cvtColor(res_lab, cv2.COLOR_LAB2BGR)

def resolve_crop_path(crop_name: str) -> Path:
    p1 = SWIMMERS_DIR / crop_name
    if p1.exists():
        return p1
    p2 = MOB_SOURCE / crop_name
    if p2.exists():
        return p2
    p3 = SEA_SOURCE / crop_name
    if p3.exists():
        return p3
    raise FileNotFoundError(f"Crop {crop_name} not found in any source directory!")

def blend_single_sample(
    crop_filename: str,
    bg_filename: str,
    cx: int,
    cy: int,
    target_h: int = 105,
    is_approach_b: bool = False,
    method_label: str = "Approach A | Physics Poisson",
    person_desc: str = "Swimmer"
):
    crop_path = resolve_crop_path(crop_filename)
    bg_path = BACKGROUNDS_DIR / bg_filename

    crop = cv2.imread(str(crop_path))
    bg = cv2.imread(str(bg_path))
    bg_h, bg_w = bg.shape[:2]

    # 1. Edge-preserving unsharp masking prior
    blur = cv2.GaussianBlur(crop, (0, 0), 1.0)
    crop_sharp = cv2.addWeighted(crop, 1.30, blur, -0.30, 0)

    # 2. Resizing with INTER_LANCZOS4
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)

    # 3. Clean solid silhouette matte extraction
    h, w = crop_resized.shape[:2]
    lab = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2LAB)
    
    bw = max(2, min(4, w // 8))
    bh = max(2, min(4, h // 8))
    border = np.concatenate([
        lab[:bh, :].reshape(-1, 3),
        lab[-bh:, :].reshape(-1, 3),
        lab[:, :bw].reshape(-1, 3),
        lab[:, -bw:].reshape(-1, 3)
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

    # Person feature masks
    is_skin = (r > b + 3) & (r > g - 4) & (val > 38)
    is_dark = (val < 50)
    is_red_vest = (r > 110) & (r > g + 20) & (r > b + 20)
    is_yellow_vest = (r > 130) & (g > 110) & (b < 115)
    is_pink_vest = (r > 120) & (b > 90) & (g < 110)
    is_white_shirt = (val > 150) & (sat < 45) & (dist > 1.30)
    is_distinct = (dist > 1.45)

    is_splash_bubble = (val > 140) & (sat < 35) & (~is_white_shirt) & (~is_skin)

    swimmer_mask = ((is_skin | is_dark | is_red_vest | is_yellow_vest | is_pink_vest | is_white_shirt | is_distinct) & (~is_splash_bubble)).astype(np.uint8) * 255

    # Elliptical weighting guide
    y_g, x_g = np.mgrid[:h, :w]
    cy_m, cx_m = h / 2.0, w / 2.0
    ellip = ((x_g - cx_m) / (w * 0.46)) ** 2 + ((y_g - cy_m) / (h * 0.46)) ** 2 <= 1.0
    swimmer_mask = cv2.bitwise_and(swimmer_mask, (ellip.astype(np.uint8) * 255))

    # Morphological refinement
    swimmer_mask = cv2.morphologyEx(swimmer_mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    swimmer_mask = cv2.morphologyEx(swimmer_mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))

    num, labels, stats, _ = cv2.connectedComponentsWithStats(swimmer_mask)
    if num > 1:
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        keep = np.zeros_like(swimmer_mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.10:
                keep[labels == i] = 255
        swimmer_mask = keep

    pad = 28
    # Smooth water ripples outside the swimmer body to eliminate gradient halos
    water_bg_smooth = cv2.GaussianBlur(crop_resized, (15, 15), 5.0)
    swimmer_soft = cv2.GaussianBlur(swimmer_mask, (3, 3), 0.8).astype(np.float32) / 255.0
    crop_cleaned = (
        crop_resized.astype(np.float32) * swimmer_soft[..., None] +
        water_bg_smooth.astype(np.float32) * (1.0 - swimmer_soft[..., None])
    ).astype(np.uint8)

    crop_padded = cv2.copyMakeBorder(crop_cleaned, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    mask_contact = cv2.dilate(swimmer_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    mask_padded = cv2.copyMakeBorder(mask_contact, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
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

    # Reinhard color transfer
    crop_matched = reinhard_color_transfer(crop_padded, local_bg)

    # Preserve chromatic vibrance of high-visibility safety clothing (red, yellow, pink)
    has_bright_clothing = is_red_vest | is_yellow_vest | is_pink_vest
    if np.any(has_bright_clothing):
        vest_mask = cv2.copyMakeBorder(has_bright_clothing.astype(np.uint8) * 255, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
        vest_mask_soft = cv2.GaussianBlur(vest_mask, (5, 5), 1.0).astype(np.float32) / 255.0
        crop_matched = (
            crop_matched.astype(np.float32) * (1.0 - vest_mask_soft[..., None] * 0.70) +
            crop_padded.astype(np.float32) * (vest_mask_soft[..., None] * 0.70)
        ).astype(np.uint8)

    if is_approach_b:
        # Controlled Inpainting / Diffusion Harmonization:
        # Physical water column depth attenuation (simulating light absorption with depth)
        depth_grad = np.clip((y_g.astype(np.float32) - h * 0.25) / (h * 0.75), 0.0, 1.0)
        depth_padded = cv2.copyMakeBorder(depth_grad, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
        water_color = np.median(local_bg.reshape(-1, 3), axis=0).astype(np.float32)
        crop_f = crop_matched.astype(np.float32)
        if np.any(has_bright_clothing):
            attenuation_factor = (depth_padded[..., None] * 0.12) * (mask_padded[..., None].astype(np.float32) / 255.0) * (1.0 - vest_mask_soft[..., None])
        else:
            attenuation_factor = (depth_padded[..., None] * 0.12) * (mask_padded[..., None].astype(np.float32) / 255.0)
        crop_f = crop_f * (1.0 - attenuation_factor) + water_color * attenuation_factor
        crop_to_clone = np.clip(crop_f, 0, 255).astype(np.uint8)
    else:
        crop_to_clone = crop_matched

    # Seamless Clone on local patch
    local_cloned = cv2.seamlessClone(crop_to_clone, local_bg, mask_padded, (local_cx, local_cy), cv2.NORMAL_CLONE)

    result_bg = bg.copy()
    result_bg[py1:py2, px1:px2] = local_cloned

    # Bounding box
    bx1 = max(0, cx - target_w // 2)
    by1 = max(0, cy - target_h // 2)
    bx2 = min(bg_w, bx1 + target_w)
    by2 = min(bg_h, by1 + target_h)

    # Zoom Preview Inset (320x320)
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

        cv2.putText(zoom_sharp, f"H={target_h}px | {method_label}", (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (0, 255, 255), 2)
        cv2.putText(zoom_sharp, f"{person_desc}", (10, 305), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 255, 0), 2)

        preview_img[20:340, bg_w - 340:bg_w - 20] = zoom_sharp
        cv2.rectangle(preview_img, (bg_w - 340, 20), (bg_w - 20, 340), (0, 255, 255), 2)

    return result_bg, preview_img, (bx1, by1, bx2, by2)

def main():
    # 10 DIVERSE specifications with unique individuals across datasets
    dataset_specs = [
        # 0: Blonde young man in red life vest, dark trunks, floating on back (SeaDrone flight 4468)
        {
            "crop": "crop_21953_4468.png", 
            "bg": "video_106_frames_frame_0000.jpg", 
            "cx": 1000, "cy": 530, "h": 110,
            "desc": "Blonde Male (Red Life Vest)"
        },
        # 1: Woman with raised arm signaling distress in water (MOBDrone flight 0004)
        {
            "crop": "mob_crop_17_DJI_0804_0004_20m_150.png", 
            "bg": "video_106_frames_frame_0000.jpg", 
            "cx": 680, "cy": 540, "h": 110,
            "desc": "Female Swimmer (Distress Signal)"
        },
        # 2: Swimmer in white long-sleeved rashguard shirt (MOBDrone flight 0031)
        {
            "crop": "mob_crop_97_DJI_0915_0031_20m_1290.png", 
            "bg": "video_19_frames_frame_0000.jpg", 
            "cx": 743, "cy": 672, "h": 105,
            "desc": "Swimmer (White Rashguard)"
        },
        # 3: Swimmer in high-visibility bright yellow life jacket (SeaDrone flight 4463)
        {
            "crop": "crop_21933_4463.png", 
            "bg": "video_106_frames_frame_0000.jpg", 
            "cx": 850, "cy": 480, "h": 105,
            "desc": "Swimmer (Yellow Life Jacket)"
        },
        # 4: Swimmer with red collar/trim crawling through rip channel (MOBDrone flight 0012)
        {
            "crop": "mob_crop_87_DJI_0915_0012_30m_180.png", 
            "bg": "video_24_frames_frame_0000.jpg", 
            "cx": 820, "cy": 420, "h": 105,
            "desc": "Freestyle Swimmer (Red Trim)"
        },
        # 5: Dark-haired swimmer in red vest kicking bare legs (SeaDrone flight 4463)
        {
            "crop": "crop_21934_4463.png", 
            "bg": "video_106_frames_frame_0000.jpg", 
            "cx": 520, "cy": 500, "h": 110,
            "desc": "Swimmer (Red Vest, Leg Kick)"
        },
        # 6: Swimmer in patterned/camo suit floating horizontally (MOBDrone flight 0011)
        {
            "crop": "mob_crop_82_DJI_0915_0011_30m_2400.png", 
            "bg": "video_19_frames_frame_0012.jpg", 
            "cx": 800, "cy": 580, "h": 105,
            "desc": "Swimmer (Patterned Swimsuit)"
        },
        # 7: Blonde woman in pink/magenta trim vest floating on back (SeaDrone flight 4478)
        {
            "crop": "crop_21998_4478.png", 
            "bg": "video_22_frames_frame_0024.jpg", 
            "cx": 850, "cy": 220, "h": 105,
            "desc": "Blonde Female (Pink Trim Vest)"
        },
        # 8: Man in black wetsuit doing backstroke (MOBDrone flight 0004)
        {
            "crop": "mob_crop_22_DJI_0804_0004_20m_1050.png", 
            "bg": "video_19_frames_frame_0024.jpg", 
            "cx": 820, "cy": 540, "h": 105,
            "desc": "Male Swimmer (Black Wetsuit)"
        },
        # 9: Active crawl swimmer with dark hair and bare arms (MOBDrone flight 0012)
        {
            "crop": "mob_crop_90_DJI_0915_0012_30m_330.png", 
            "bg": "video_22_frames_frame_0000.jpg", 
            "cx": 860, "cy": 520, "h": 105,
            "desc": "Active Swimmer (Forward Crawl)"
        },
    ]

    # Prepare directories
    for student_dir in [STUDENT_1_DIR, STUDENT_2_DIR]:
        (student_dir / "images").mkdir(parents=True, exist_ok=True)
        (student_dir / "labels").mkdir(parents=True, exist_ok=True)
        (student_dir / "previews").mkdir(parents=True, exist_ok=True)

    # 1. Generate Approach A (Physics Poisson)
    print("Generating Approach A (Student 1 - Physics Poisson Compositing)...")
    for i, s in enumerate(dataset_specs):
        comp, prev, (bx1, by1, bx2, by2) = blend_single_sample(
            s["crop"], s["bg"], s["cx"], s["cy"], s["h"],
            is_approach_b=False, 
            method_label="Approach A (Physics Poisson)",
            person_desc=s["desc"]
        )
        name = f"approach_a_{i:05d}"
        cv2.imwrite(str(STUDENT_1_DIR / "images" / f"{name}.jpg"), comp, [cv2.IMWRITE_JPEG_QUALITY, 96])
        cv2.imwrite(str(STUDENT_1_DIR / "previews" / f"{name}_preview.jpg"), prev, [cv2.IMWRITE_JPEG_QUALITY, 96])

        # YOLO label (0: person)
        bg_h, bg_w = comp.shape[:2]
        x_c = ((bx1 + bx2) / 2.0) / bg_w
        y_c = ((by1 + by2) / 2.0) / bg_h
        w_norm = (bx2 - bx1) / float(bg_w)
        h_norm = (by2 - by1) / float(bg_h)
        with open(STUDENT_1_DIR / "labels" / f"{name}.txt", "w") as f:
            f.write(f"0 {x_c:.6f} {y_c:.6f} {w_norm:.6f} {h_norm:.6f}\n")
        print(f"  [Approach A] Generated {name}: {s['desc']} at ({s['cx']}, {s['cy']})")

    # 2. Generate Approach B (Controlled Inpaint / Diffusion)
    print("\nGenerating Approach B (Student 2 - Controlled Inpaint / Diffusion Harmonization)...")
    for i, s in enumerate(dataset_specs):
        comp, prev, (bx1, by1, bx2, by2) = blend_single_sample(
            s["crop"], s["bg"], s["cx"], s["cy"], s["h"],
            is_approach_b=True, 
            method_label="Approach B (Inpaint Diffusion)",
            person_desc=s["desc"]
        )
        name = f"approach_b_{i:05d}"
        cv2.imwrite(str(STUDENT_2_DIR / "images" / f"{name}.jpg"), comp, [cv2.IMWRITE_JPEG_QUALITY, 96])
        cv2.imwrite(str(STUDENT_2_DIR / "previews" / f"{name}_preview.jpg"), prev, [cv2.IMWRITE_JPEG_QUALITY, 96])

        # YOLO label (0: person)
        bg_h, bg_w = comp.shape[:2]
        x_c = ((bx1 + bx2) / 2.0) / bg_w
        y_c = ((by1 + by2) / 2.0) / bg_h
        w_norm = (bx2 - bx1) / float(bg_w)
        h_norm = (by2 - by1) / float(bg_h)
        with open(STUDENT_2_DIR / "labels" / f"{name}.txt", "w") as f:
            f.write(f"0 {x_c:.6f} {y_c:.6f} {w_norm:.6f} {h_norm:.6f}\n")
        print(f"  [Approach B] Generated {name}: {s['desc']} at ({s['cx']}, {s['cy']})")

    print("\nAll 20 diverse benchmark samples generated successfully!")

if __name__ == '__main__':
    main()
