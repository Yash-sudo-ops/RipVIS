"""Pick a spot on a test frame where a swimmer can sit on calm, open water."""

import cv2
import numpy as np

MAX_MEAN_GRAY = 172       # brighter neighbourhoods are foam, glare or sky
MAX_STD_GRAY = 46         # busier neighbourhoods are breaking surf
MAX_FOAM_FRACTION = 0.06  # whitewater pixels allowed nearby
MAX_SKY_FRACTION = 0.20


def find_water_spot(frame: np.ndarray, swimmer_size: int, rng: np.random.Generator,
                    edge_margin: float = 0.15, tries: int = 100) -> tuple[int, int] | None:
    """Random (x, y) whose surroundings look like calm open water, or None."""
    H, W = frame.shape[:2]
    r = int(swimmer_size * 1.25)
    mx, my = max(int(W * edge_margin), r + 1), max(int(H * edge_margin), r + 1)
    if W <= 2 * mx or H <= 2 * my:
        return None
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    for _ in range(tries):
        x, y = int(rng.integers(mx, W - mx)), int(rng.integers(my, H - my))
        g = gray[y - r:y + r, x - r:x + r]
        s, v = hsv[y - r:y + r, x - r:x + r, 1], hsv[y - r:y + r, x - r:x + r, 2]
        bgr = frame[y - r:y + r, x - r:x + r].reshape(-1, 3).mean(axis=0)
        sandy = bgr[2] > bgr[0] + 10 and s.mean() < 90
        skyish = ((s < 45) & (v > 140)).mean() > MAX_SKY_FRACTION
        foamy = (g > g.mean() + 45).mean() > MAX_FOAM_FRACTION
        if g.mean() <= MAX_MEAN_GRAY and g.std() <= MAX_STD_GRAY and not (sandy or skyish or foamy):
            return x, y
    return None
