"""Rank training swimmers by how visible and sharp they are, so training can skip the weakest."""

import cv2
import numpy as np

from data import Sample


def quality_scores(samples: list[Sample]) -> list[float]:
    """0..1 per sample: rank average of swimmer contrast against nearby water and sharpness."""
    contrast, sharp = [], []
    for s in samples:
        gray = cv2.imread(str(s.image), cv2.IMREAD_GRAYSCALE)
        x1, y1, x2, y2 = s.bbox
        pad = max(x2 - x1, y2 - y1) // 2
        ring = gray[max(0, y1 - pad):y2 + pad, max(0, x1 - pad):x2 + pad].astype(np.float32)
        inner = gray[y1:y2, x1:x2].astype(np.float32)
        contrast.append(abs(float(inner.mean()) - float(np.median(ring))) + float(inner.std()))
        sharp.append(float(cv2.Laplacian(inner, cv2.CV_32F).var()))
    ranks = lambda v: np.argsort(np.argsort(v)) / max(1, len(v) - 1)
    return list((ranks(contrast) + ranks(sharp)) / 2)


def keep_best(samples: list[Sample], scores: list[float], keep: float) -> list[Sample]:
    """The top `keep` fraction by score (keep >= 1 keeps everything)."""
    if keep >= 1.0:
        return samples
    order = np.argsort(scores)[::-1][:max(1, round(len(samples) * keep))]
    return [samples[i] for i in sorted(order)]
