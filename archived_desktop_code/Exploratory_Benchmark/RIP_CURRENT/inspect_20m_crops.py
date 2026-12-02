import cv2
import numpy as np
from pathlib import Path

crops = sorted(list(Path('data/mobdrone_swimmers').glob('*20m*.png')))
print(f"Found {len(crops)} 20m crops:")
for c in crops:
    img = cv2.imread(str(c))
    h, w = img.shape[:2]
    print(f"{c.name}: shape=({h}, {w}), aspect={w/h:.2f}")
