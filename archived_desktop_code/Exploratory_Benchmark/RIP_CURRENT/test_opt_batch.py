import cv2
import numpy as np
import json
from pathlib import Path

def composite_pure_optical(crop_bgr, bg_bgr, cx, cy, target_h=115):
    bg_h, bg_w = bg_bgr.shape[:2]
    aspect = crop_bgr.shape[1] / float(crop_bgr.shape[0])
    target_w = max(24, int(target_h * aspect))

    # 1. Micro-contrast sharpen crop
    blur = cv2.GaussianBlur(crop_bgr, (0, 0), 1.0)
    crop_sharp = cv2.addWeighted(crop_bgr, 1.40, blur, -0.40, 0)
    crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)

    # 2. Extract tight human matte
    h, w = crop_resized.shape[:2]
    lab = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2LAB)
    border = np.concatenate([lab[:4, :].reshape(-1,3), lab[-4:, :].reshape(-1,3), lab[:, :4].reshape(-1,3), lab[:, -4:].reshape(-1,3)], axis=0)
    bg_med = np.median(border, axis=0)
    bg_std = np.std(border, axis=0) + 1e-3
    dist = np.sqrt(np.sum(((lab.astype(np.float32) - bg_med) / bg_std) ** 2, axis=2))
    r, b = crop_resized[..., 2].astype(float), crop_resized[..., 0].astype(float)
    val = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2HSV)[..., 2]

    fg = (dist > 1.42) | (val < 48) | (r > b + 5)
    mask = fg.astype(np.uint8) * 255

    y_g, x_g = np.mgrid[:h, :w]
    cy_m, cx_m = h / 2.0, w / 2.0
    ellip = ((x_g - cx_m)/(w * 0.47))**2 + ((y_g - cy_m)/(h * 0.47))**2 <= 1.0
    mask = cv2.bitwise_and(mask, (ellip.astype(np.uint8) * 255))

    mask = cv2.erode(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)), iterations=1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))

    num, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num > 1:
        max_a = np.max(stats[1:, cv2.CC_STAT_AREA])
        keep = np.zeros_like(mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= max_a * 0.12:
                keep[labels == i] = 255
        mask = keep

    dist_in = cv2.distanceTransform(mask, cv2.DIST_L2, 3)
    dist_out = cv2.distanceTransform(255 - mask, cv2.DIST_L2, 3)
    alpha = np.clip((dist_in - dist_out + 0.8) / 1.6, 0.0, 1.0)[:, :, None]

    # Placement
    px1, py1 = cx - target_w // 2, cy - target_h // 2
    px2, py2 = px1 + target_w, py1 + target_h
    bg_patch = bg_bgr[py1:py2, px1:px2].astype(np.float32)

    # Physical Submersion Depth Map
    y_norm = np.linspace(0, 1, target_h)[:, None, None]
    depth = np.clip((y_norm - 0.24) / 0.76, 0.0, 1.0)

    # Beer-Lambert optical extinction
    t_b = np.exp(-0.08 * depth)
    t_g = np.exp(-0.25 * depth)
    t_r = np.exp(-0.85 * depth)
    t_vec = np.concatenate([t_b, t_g, t_r], axis=2)

    swimmer_f = crop_resized.astype(np.float32)
    swimmer_submerged = swimmer_f * t_vec + bg_patch * (1.0 - t_vec)

    comp_patch = swimmer_submerged * alpha + bg_patch * (1.0 - alpha)

    # Waterline meniscus froth
    waterline = ((dist_in > 0) & (dist_in < 2.5) & (depth[:, :, 0] > 0.12) & (depth[:, :, 0] < 0.45))
    foam_alpha = (waterline.astype(np.float32) * 0.40)[:, :, None]
    froth_color = np.array([240, 248, 255], dtype=np.float32)
    comp_patch = comp_patch * (1.0 - foam_alpha) + froth_color * foam_alpha

    result = bg_bgr.copy()
    result[py1:py2, px1:px2] = np.clip(comp_patch, 0, 255).astype(np.uint8)

    # Zoom preview
    z_pad = int(target_h * 0.70)
    crop_z = result[max(0, cy - z_pad):min(bg_h, cy + z_pad), max(0, cx - z_pad):min(bg_w, cx + z_pad)]
    zoom = cv2.resize(crop_z, (320, 320), interpolation=cv2.INTER_LANCZOS4)
    blur_z = cv2.GaussianBlur(zoom, (0, 0), 1.0)
    zoom_sharp = cv2.addWeighted(zoom, 1.35, blur_z, -0.35, 0)

    cv2.putText(zoom_sharp, f"Realistic Swimmer (Alt 20m)", (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
    cv2.putText(zoom_sharp, "Crisp Anatomy | Zero Halos", (10, 305), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (0, 255, 0), 2)

    result[20:340, bg_w - 340:bg_w - 20] = zoom_sharp
    cv2.rectangle(result, (bg_w - 340, 20), (bg_w - 20, 340), (0, 255, 255), 2)
    cv2.rectangle(result, (px1, py1), (px2, py2), (0, 255, 0), 2)
    return result

if __name__ == "__main__":
    tests = [
        ("mob_crop_14_DJI_0804_0004_20m_120.png", "video_19_frames_frame_0000.jpg", 750, 480, 115, "test_opt_1.jpg"),
        ("mob_crop_23_DJI_0804_0004_20m_1110.png", "video_106_frames_frame_0000.jpg", 800, 500, 120, "test_opt_2.jpg"),
        ("mob_crop_18_DJI_0804_0004_20m_150.png", "video_19_frames_frame_0024.jpg", 850, 450, 110, "test_opt_3.jpg"),
    ]
    crops_dir = Path("data/mobdrone_swimmers")
    bgs_dir = Path("data/ripvis_backgrounds")

    for crop_name, bg_name, cx, cy, th, out_name in tests:
        c = cv2.imread(str(crops_dir / crop_name))
        b = cv2.imread(str(bgs_dir / bg_name))
        res = composite_pure_optical(c, b, cx, cy, target_h=th)
        out_p = f"/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/{out_name}"
        cv2.imwrite(out_p, res, [cv2.IMWRITE_JPEG_QUALITY, 96])
        print("Generated:", out_p)
