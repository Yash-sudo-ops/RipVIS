"""The inpaint mask. Training and testing both use this one function so they always agree."""

import cv2
import numpy as np


def ellipse_mask(size: int, center: tuple[float, float], width: float, height: float,
                 pad: float = 1.1) -> np.ndarray:
    """Filled ellipse (uint8 0/255) inscribed in a width x height box, grown by `pad`."""
    mask = np.zeros((size, size), np.uint8)
    axes = (max(2, round(width * pad / 2)), max(2, round(height * pad / 2)))
    cv2.ellipse(mask, (round(center[0]), round(center[1])), axes, 0, 0, 360, 255, -1)
    return mask


def canonical_swimmer_mask(size: int, center: tuple[float, float], length: float,
                            width: float, pad: float = 1.08) -> np.ndarray:
    """Connected top-down freestyle anatomy prior: head, torso, two arms and two legs.

    This is an inpainting region, not a rendered silhouette. It gives diffusion enough freedom
    for natural anatomy while preventing the unstructured human-like mass produced by an ellipse.
    """
    mask = np.zeros((size, size), np.uint8)
    cx, cy = center
    length, width = max(28.0, length), max(18.0, width)
    point = lambda dx, dy: (round(cx + dx * length), round(cy + dy * width))
    thickness = max(3, round(width * 0.20))

    # Head and neck connect to a long torso/hip capsule.
    cv2.circle(mask, point(-0.39, 0), max(3, round(width * 0.16)), 255, -1)
    cv2.line(mask, point(-0.32, 0), point(0.12, 0), 255, max(5, round(width * 0.34)))

    # Asymmetric freestyle stroke: one forward arm and one arm sweeping alongside the body.
    shoulder = point(-0.20, 0)
    cv2.line(mask, shoulder, point(-0.47, -0.28), 255, thickness)
    cv2.line(mask, point(-0.16, 0.07), point(0.06, 0.38), 255, thickness)

    # Two individually visible, connected trailing legs.
    hip = point(0.10, 0)
    cv2.line(mask, hip, point(0.48, -0.11), 255, max(3, round(width * 0.16)))
    cv2.line(mask, point(0.10, 0.04), point(0.47, 0.15), 255, max(3, round(width * 0.16)))

    radius = max(1, round((pad - 1.0) * width / 2))
    if radius > 0:
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1,) * 2)
        mask = cv2.dilate(mask, kernel)
    return mask


def interaction_mask(subject_mask: np.ndarray, pad_fraction: float) -> np.ndarray:
    """Binary diffusion canvas around a swimmer, wide enough for wake and surface interaction."""
    binary = (subject_mask > 0).astype(np.uint8) * 255
    if not np.any(binary) or pad_fraction <= 0:
        return binary
    _, _, width, height = cv2.boundingRect(binary)
    radius = max(1, round(max(width, height) * pad_fraction))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1,) * 2)
    return cv2.dilate(binary, kernel)


def _component_aware_body(mask: np.ndarray) -> np.ndarray:
    """Keep a torso/core plus plausible nearby limb fragments, excluding remote foam and wake.

    The largest component anchors the body. A disconnected component is admitted only when it is
    close to that core and either elongated like a limb or substantial enough to be another body
    part. A small closing operation then joins joint-sized gaps; the final largest component drops
    anything that was not actually connected.
    """
    binary = (mask > 0).astype(np.uint8)
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(binary, 8)
    if count <= 1:
        return np.zeros_like(mask)
    core_id = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    core = (labels == core_id).astype(np.uint8)
    core_area = int(stats[core_id, cv2.CC_STAT_AREA])
    height, width = mask.shape
    scale = max(height, width)
    gap_limit = max(2.0, 0.09 * scale)
    selected = core.copy()
    # Distance to the core makes proximity independent of component centroid/rotation.
    distance = cv2.distanceTransform(1 - core, cv2.DIST_L2, 5)
    for label in range(1, count):
        if label == core_id:
            continue
        component = labels == label
        area = int(stats[label, cv2.CC_STAT_AREA])
        cw, ch = int(stats[label, cv2.CC_STAT_WIDTH]), int(stats[label, cv2.CC_STAT_HEIGHT])
        elongation = max(cw, ch) / max(1, min(cw, ch))
        nearest = float(distance[component].min()) if np.any(component) else float("inf")
        plausible_size = area >= max(5, round(core_area * 0.025))
        limb_like = elongation >= 1.55 and area >= max(4, round(core_area * 0.008))
        if nearest <= gap_limit and (plausible_size or limb_like):
            selected[component] = 1

    close_radius = max(1, round(scale * 0.018))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * close_radius + 1,) * 2)
    connected = cv2.morphologyEx(selected * 255, cv2.MORPH_CLOSE, kernel)
    n, labels, stats, _ = cv2.connectedComponentsWithStats((connected > 0).astype(np.uint8), 8)
    if n <= 1:
        return core * 255
    largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    return (labels == largest).astype(np.uint8) * 255


def source_silhouette_mask(composite: np.ndarray, background: np.ndarray,
                           bbox: tuple[int, int, int, int], threshold: int = 18,
                           dilate: float = 0.035) -> np.ndarray:
    """Extract a bbox-local swimmer silhouette from a composite/clean-frame pair.

    JPEG noise is suppressed with a small blur before differencing. Components are filtered but
    not collapsed to one blob: separated arms, legs, bubbles, and wake are useful pose cues.
    """
    x1, y1, x2, y2 = bbox
    a, b = composite[y1:y2, x1:x2], background[y1:y2, x1:x2]
    if a.size == 0 or a.shape != b.shape:
        return np.zeros((max(1, y2 - y1), max(1, x2 - x1)), np.uint8)
    a = cv2.GaussianBlur(a, (3, 3), 0)
    b = cv2.GaussianBlur(b, (3, 3), 0)
    delta = cv2.absdiff(a, b).max(axis=2)
    mask = (delta >= threshold).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))

    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    cleaned = np.zeros_like(mask)
    min_area = max(4, round(mask.size * 0.0015))
    for label in range(1, n):
        if stats[label, cv2.CC_STAT_AREA] >= min_area:
            cleaned[labels == label] = 255
    cleaned = _component_aware_body(cleaned)
    radius = max(1, round(max(mask.shape) * dilate))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1,) * 2)
    cleaned = cv2.dilate(cleaned, kernel)
    # A failed extraction must not silently give the inpainting model an empty target.
    if np.count_nonzero(cleaned) < max(16, round(mask.size * 0.01)):
        h, w = mask.shape
        return ellipse_mask(max(h, w), (w / 2, h / 2), w, h)[:h, :w]
    return cleaned
