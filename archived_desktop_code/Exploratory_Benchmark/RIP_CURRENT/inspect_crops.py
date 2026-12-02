import cv2
import glob
from pathlib import Path

crops = sorted(glob.glob("/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/data/mobdrone_swimmers/*.png"))
print(f"Total crops: {len(crops)}")

for i, c in enumerate(crops):
    img = cv2.imread(c)
    if img is None: continue
    h, w = img.shape[:2]
    # Laplacian variance measures sharpness
    sharpness = cv2.Laplacian(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()
    name = Path(c).name
    print(f"[{i:02d}] {name} - Size: {w}x{h} - Sharpness: {sharpness:.1f}")
