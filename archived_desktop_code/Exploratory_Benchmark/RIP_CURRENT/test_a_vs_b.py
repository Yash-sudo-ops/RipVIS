import cv2
import numpy as np

crop = cv2.imread('data/mobdrone_swimmers/mob_crop_22_DJI_0804_0004_20m_1050.png')
bg = cv2.imread('data/ripvis_backgrounds/video_19_frames_frame_0000.jpg')
bg_h, bg_w = bg.shape[:2]

blur = cv2.GaussianBlur(crop, (0, 0), 1.0)
crop_sharp = cv2.addWeighted(crop, 1.35, blur, -0.35, 0)

target_h = 105
aspect = crop.shape[1] / float(crop.shape[0])
target_w = max(26, int(target_h * aspect))
crop_resized = cv2.resize(crop_sharp, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)

h, w = crop_resized.shape[:2]
lab = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2LAB)
border = np.concatenate([lab[:4, :].reshape(-1, 3), lab[-4:, :].reshape(-1, 3), lab[:, :4].reshape(-1, 3), lab[:, -4:].reshape(-1, 3)], axis=0)
bg_med = np.median(border, axis=0)
bg_std = np.std(border, axis=0) + 1e-3
dist = np.sqrt(np.sum(((lab.astype(np.float32) - bg_med) / bg_std) ** 2, axis=2))
val = cv2.cvtColor(crop_resized, cv2.COLOR_BGR2HSV)[..., 2]
r, b = crop_resized[..., 2].astype(float), crop_resized[..., 0].astype(float)
is_body = (dist > 1.45) | (val < 50) | (r > b + 4)
mask = (is_body).astype(np.uint8) * 255

y_g, x_g = np.mgrid[:h, :w]
cy_m, cx_m = h / 2.0, w / 2.0
ellip = ((x_g - cx_m) / (w * 0.47)) ** 2 + ((y_g - cy_m) / (h * 0.47)) ** 2 <= 1.0
mask = cv2.bitwise_and(mask, (ellip.astype(np.uint8) * 255))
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

cx, cy = 740, 610
pw, ph = crop_padded.shape[1], crop_padded.shape[0]
extra_m = 25
px1, py1 = max(0, cx - pw // 2 - extra_m), max(0, cy - ph // 2 - extra_m)
px2, py2 = min(bg_w, px1 + pw + 2 * extra_m), min(bg_h, py1 + ph + 2 * extra_m)

local_bg = bg[py1:py2, px1:px2].copy()
local_cx, local_cy = cx - px1, cy - py1

# Method A: Standard Reinhard
s_lab = cv2.cvtColor(crop_padded, cv2.COLOR_BGR2LAB).astype(np.float32)
t_lab = cv2.cvtColor(local_bg, cv2.COLOR_BGR2LAB).astype(np.float32)
s_mean, s_std = np.mean(s_lab, axis=(0, 1)), np.std(s_lab, axis=(0, 1)) + 1e-4
t_mean, t_std = np.mean(t_lab, axis=(0, 1)), np.std(t_lab, axis=(0, 1)) + 1e-4
res_lab_a = (s_lab - s_mean) * (t_std / s_std) + t_mean
crop_matched_a = cv2.cvtColor(np.clip(res_lab_a, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
clone_a = cv2.seamlessClone(crop_matched_a, local_bg, mask_padded, (local_cx, local_cy), cv2.NORMAL_CLONE)

# Method B: Controlled Harmonization (Atmospheric light scattering + soft edge gradient)
# Multi-moment harmonization preserves skin hue while adapting illumination
res_lab_b = s_lab.copy()
# Adapt L (luminance) fully to target ocean lighting
res_lab_b[..., 0] = (s_lab[..., 0] - s_mean[0]) * (t_std[0] / s_std[0]) + t_mean[0]
# Adapt A & B (chrominance) gently (70% target shift, 30% original) to keep skin warmth natural
res_lab_b[..., 1] = s_lab[..., 1] + (t_mean[1] - s_mean[1]) * 0.70
res_lab_b[..., 2] = s_lab[..., 2] + (t_mean[2] - s_mean[2]) * 0.70
crop_matched_b = cv2.cvtColor(np.clip(res_lab_b, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
clone_b = cv2.seamlessClone(crop_matched_b, local_bg, mask_padded, (local_cx, local_cy), cv2.NORMAL_CLONE)

z_pad = int(target_h * 0.70)
zx1, zy1 = max(0, cx - z_pad), max(0, cy - z_pad)
zx2, zy2 = min(bg_w, cx + z_pad), min(bg_h, cy + z_pad)

comp_a = bg.copy()
comp_a[py1:py2, px1:px2] = clone_a
zoom_a = cv2.resize(comp_a[zy1:zy2, zx1:zx2], (320, 320), interpolation=cv2.INTER_LANCZOS4)

comp_b = bg.copy()
comp_b[py1:py2, px1:px2] = clone_b
zoom_b = cv2.resize(comp_b[zy1:zy2, zx1:zx2], (320, 320), interpolation=cv2.INTER_LANCZOS4)

cv2.imwrite('test_a_vs_b_zoom_a.jpg', zoom_a)
cv2.imwrite('test_a_vs_b_zoom_b.jpg', zoom_b)
print("Generated comparison!")
