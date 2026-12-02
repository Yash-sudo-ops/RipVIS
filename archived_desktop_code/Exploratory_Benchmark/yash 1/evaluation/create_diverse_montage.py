import cv2
import numpy as np
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
prev_a_dir = BASE_DIR / "student_1_physics_compositing" / "outputs" / "previews"
prev_b_dir = BASE_DIR / "student_2_controlled_diffusion" / "outputs" / "previews"
out_dir = BASE_DIR / "evaluation" / "reports"
out_dir.mkdir(parents=True, exist_ok=True)

previews_a = sorted(list(prev_a_dir.glob("*.jpg")))
previews_b = sorted(list(prev_b_dir.glob("*.jpg")))

print(f"Approach A previews: {len(previews_a)}")
print(f"Approach B previews: {len(previews_b)}")

tiles = []
for i in range(min(10, len(previews_a), len(previews_b))):
    img_a = cv2.imread(str(previews_a[i]))
    w = img_a.shape[1]
    zoom_a = img_a[20:340, w-340:w-20].copy()
    zoom_a = cv2.resize(zoom_a, (280, 280))

    img_b = cv2.imread(str(previews_b[i]))
    zoom_b = img_b[20:340, w-340:w-20].copy()
    zoom_b = cv2.resize(zoom_b, (280, 280))

    tile_pair = np.hstack([zoom_a, zoom_b])
    tiles.append(tile_pair)

grid_rows = []
for r in range(5):
    row = np.hstack([tiles[r*2], tiles[r*2 + 1]])
    grid_rows.append(row)

montage = np.vstack(grid_rows)

header = np.zeros((60, montage.shape[1], 3), dtype=np.uint8)
cv2.putText(header, "10 DIVERSE INDIVIDUALS BENCHMARK (APPROACH A vs APPROACH B)", (30, 42), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 255), 2)
final_montage = np.vstack([header, montage])

out_p = out_dir / "all_10_diverse_subjects_comparison.jpg"
cv2.imwrite(str(out_p), final_montage, [cv2.IMWRITE_JPEG_QUALITY, 96])
print(f"Saved 10 diverse subjects montage to {out_p}")
