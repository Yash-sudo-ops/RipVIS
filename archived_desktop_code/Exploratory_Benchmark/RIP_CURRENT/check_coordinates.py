import cv2
import numpy as np
from pathlib import Path

DATA_DIR = Path("data/ripvis_backgrounds")

configs = [
    ("video_19_frames_frame_0000.jpg", 743, 672),
    ("video_106_frames_frame_0000.jpg", 1210, 626),
    ("video_19_frames_frame_0024.jpg", 820, 540),
    ("video_106_frames_frame_0036.jpg", 1150, 580),
    ("video_22_frames_frame_0000.jpg", 920, 550),
    ("video_24_frames_frame_0000.jpg", 940, 460),
    ("video_106_frames_frame_0024.jpg", 1050, 520),
    ("video_19_frames_frame_0012.jpg", 780, 580),
    ("video_22_frames_frame_0024.jpg", 880, 500),
    ("video_106_frames_frame_0048.jpg", 1180, 560),
]

patches = []
for i, (bg_name, cx, cy) in enumerate(configs):
    bg = cv2.imread(str(DATA_DIR / bg_name))
    h, w = bg.shape[:2]
    p = bg[max(0, cy-120):min(h, cy+120), max(0, cx-120):min(w, cx+120)]
    # calculate brightness/foam
    mean_val = np.mean(p)
    max_val = np.max(p)
    print(f"Sample {i}: {bg_name} at ({cx}, {cy}) -> patch shape {p.shape}, mean={mean_val:.1f}, max={max_val}")
    cv2.putText(p, f"#{i}: {bg_name[:12]} ({cx},{cy})", (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
    patches.append(cv2.resize(p, (200, 200)))

# Create a 2x5 grid of patches
top_row = np.hstack(patches[:5])
bot_row = np.hstack(patches[5:])
grid = np.vstack([top_row, bot_row])
cv2.imwrite("test_background_patches_grid.jpg", grid)
print("Saved test_background_patches_grid.jpg")
