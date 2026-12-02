import cv2
import numpy as np

def reinhard_color_transfer(source_bgr, target_bgr):
    """Transfers the color palette of target_bgr to source_bgr in Lab space."""
    s_lab = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    t_lab = cv2.cvtColor(target_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)

    s_mean, s_std = np.mean(s_lab, axis=(0, 1)), np.std(s_lab, axis=(0, 1)) + 1e-4
    t_mean, t_std = np.mean(t_lab, axis=(0, 1)), np.std(t_lab, axis=(0, 1)) + 1e-4

    # Scale and shift channels
    res_lab = (s_lab - s_mean) * (t_std / s_std) + t_mean
    res_lab = np.clip(res_lab, 0, 255).astype(np.uint8)
    return cv2.cvtColor(res_lab, cv2.COLOR_LAB2BGR)

def test_clones():
    crop = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/mobdrone_swimmers/mob_crop_97_DJI_0915_0031_20m_1290.png")
    bg = cv2.imread("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/ripvis_backgrounds/video_106_frames_frame_0000.jpg")
    
    bg_h, bg_w = bg.shape[:2]
    # Let target_h = 80px
    target_h = 80
    aspect = crop.shape[1] / float(crop.shape[0])
    target_w = max(24, int(target_h * aspect))
    
    # 1. Resize crop
    crop_resized = cv2.resize(crop, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
    
    cx, cy = int(bg_w * 0.55), int(bg_h * 0.45)
    x1 = cx - target_w // 2
    y1 = cy - target_h // 2
    x2 = x1 + target_w
    y2 = y1 + target_h
    
    bg_patch = bg[y1:y2, x1:x2]
    
    # 2. Reinhard color transfer to match ocean hue/lighting
    crop_matched = reinhard_color_transfer(crop_resized, bg_patch)
    
    # 3. Soft elliptical feather mask
    mask = np.zeros((target_h, target_w), dtype=np.uint8)
    cv2.ellipse(mask, (target_w // 2, target_h // 2), (int(target_w * 0.45), int(target_h * 0.45)), 0, 0, 360, 255, -1)
    mask = cv2.GaussianBlur(mask, (15, 15), 5.0)
    
    # 4. Seamless clone (NORMAL)
    center = (cx, cy)
    seamless_norm = cv2.seamlessClone(crop_matched, bg, mask, center, cv2.NORMAL_CLONE)
    
    # 5. Seamless clone (MIXED)
    seamless_mixed = cv2.seamlessClone(crop_matched, bg, mask, center, cv2.MIXED_CLONE)
    
    # 6. Soft Alpha Blend with Color Transfer
    alpha_f = (mask.astype(np.float32) / 255.0)[:, :, None]
    blend_patch = (crop_matched.astype(np.float32) * alpha_f + bg_patch.astype(np.float32) * (1.0 - alpha_f)).astype(np.uint8)
    soft_blend = bg.copy()
    soft_blend[y1:y2, x1:x2] = blend_patch

    # Save zoom insets of all 3
    pad = 50
    for name, img in [("normal_clone", seamless_norm), ("mixed_clone", seamless_mixed), ("soft_blend", soft_blend)]:
        zoom = img[max(0, y1-pad):min(bg_h, y2+pad), max(0, x1-pad):min(bg_w, x2+pad)]
        zoom_large = cv2.resize(zoom, (320, 320), interpolation=cv2.INTER_LANCZOS4)
        cv2.imwrite(f"/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/test_{name}.jpg", zoom_large)
        print(f"Wrote test_{name}.jpg")

if __name__ == '__main__':
    test_clones()
