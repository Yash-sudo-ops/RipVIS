"""Training data: swimmer windows cut from the bulk synthetic dataset, and test frame listing."""

import json
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image
from torch.utils.data import Dataset

from config import Config
from masks import ellipse_mask, interaction_mask, source_silhouette_mask


@dataclass(frozen=True)
class Sample:
    image: Path
    bbox: tuple[int, int, int, int]   # x1, y1, x2, y2 in the image's own pixels
    group: str                        # source-image id; train/val split key
    has_preview: bool = False         # the dataset's previews/ folder has an entry for it
    background: str = ""              # clean frame used to make the composite (for silhouette recovery)


def load_samples(dataset_dir: Path) -> list[Sample]:
    """Samples whose image file exists (the manifest lists more than is on disk)."""
    meta = json.loads((dataset_dir / "metadata.json").read_text())["samples"]
    samples = []
    for s in meta:
        image = dataset_dir / "images" / s["filename"]
        if image.exists():
            group = Path(s["crop_source"]).stem.rsplit("_", 1)[-1]
            has_preview = (dataset_dir / "previews" / s.get("preview", "")).is_file()
            samples.append(Sample(image, tuple(s["swimmer_bbox_px"]), group, has_preview,
                                  s.get("ripvis_background", "")))
    return samples


def split_by_group(samples: list[Sample], val_fraction: float, seed: int):
    """Hold out whole source-image groups so val never shares a swimmer with train."""
    groups = sorted({s.group for s in samples})
    np.random.default_rng(seed).shuffle(groups)
    val_groups = set(groups[:max(1, round(len(groups) * val_fraction))])
    train = [s for s in samples if s.group not in val_groups]
    val = [s for s in samples if s.group in val_groups]
    return train, val


def split_samples(samples: list[Sample], cfg: Config):
    """(train, held_out). "groups" holds out val_fraction of the swimmer groups (leak-free);
    "previews" holds out every image that has a preview (swimmers can then appear on both sides)."""
    if cfg.train_source not in ("all", "previews"):
        raise ValueError("train_source must be 'all' or 'previews'")
    if cfg.train_source == "previews":
        samples = [s for s in samples if s.has_preview]
        if not samples:
            raise ValueError("train_source='previews', but no matching preview files were found")
    if cfg.max_vest_fraction > 0:
        samples = [s for s in samples if sample_vivid_fraction(s, cfg) <= cfg.max_vest_fraction]
        if not samples:
            raise ValueError("max_vest_fraction removed every training sample")
    if cfg.min_pose_elongation > 0 or cfg.min_component_fraction > 0 or cfg.max_mask_border_fraction < 1:
        kept = []
        for sample in samples:
            elongation, component_fraction, border_fraction = silhouette_pose_metrics(sample, cfg)
            if (elongation >= cfg.min_pose_elongation and
                    component_fraction >= cfg.min_component_fraction and
                    border_fraction <= cfg.max_mask_border_fraction):
                kept.append(sample)
        samples = kept
        if not samples:
            raise ValueError("pose-quality thresholds removed every training sample")
    if cfg.val_source == "previews":
        if cfg.train_source == "previews":
            raise ValueError("val_source='previews' cannot be combined with train_source='previews'; use groups")
        return [s for s in samples if not s.has_preview], [s for s in samples if s.has_preview]
    return split_by_group(samples, cfg.val_fraction, cfg.seed)


def sample_silhouette(sample: Sample, cfg: Config, image: np.ndarray | None = None) -> np.ndarray | None:
    """Recover the person's actual pose from the synthetic composite and its clean background.

    The returned mask is bbox-local. It carries shape only; no source-person pixels are used by
    generation. Missing backgrounds deliberately fall back to the legacy ellipse at the caller.
    """
    if cfg.mask_shape == "ellipse":
        return None
    if cfg.mask_shape != "silhouette":
        raise ValueError("mask_shape must be 'silhouette' or 'ellipse'")
    background_path = cfg.test_frames_dir / sample.background
    if not sample.background or not background_path.is_file():
        return None
    image = cv2.imread(str(sample.image)) if image is None else image
    background = cv2.imread(str(background_path))
    if image is None or background is None or image.shape != background.shape:
        return None
    return source_silhouette_mask(image, background, sample.bbox,
                                  cfg.silhouette_threshold, cfg.silhouette_dilate)


def sample_vivid_fraction(sample: Sample, cfg: Config, image: np.ndarray | None = None) -> float:
    """Fraction of swimmer pixels with vivid warm vest-like colours (0 when unavailable)."""
    image = cv2.imread(str(sample.image)) if image is None else image
    if image is None:
        return 0.0
    x1, y1, x2, y2 = sample.bbox
    crop = image[y1:y2, x1:x2]
    mask = sample_silhouette(sample, cfg, image)
    if mask is None or crop.size == 0 or not np.any(mask):
        return 0.0
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    vivid = (hsv[..., 1] > 90) & (hsv[..., 2] > 90) & ((hsv[..., 0] <= 48) | (hsv[..., 0] >= 150))
    return float(np.count_nonzero(vivid & (mask > 0)) / max(1, np.count_nonzero(mask)))


def silhouette_pose_metrics(sample: Sample, cfg: Config,
                            image: np.ndarray | None = None) -> tuple[float, float, float]:
    """Return elongation, connectedness and clipping metrics for a source silhouette.

    Missing source/background pairs are accepted so ellipse-only and small synthetic tests keep
    working. Real recovered masks must look like one long, connected, uncut swimmer.
    """
    mask = sample_silhouette(sample, cfg, image)
    if mask is None or not np.any(mask):
        return float("inf"), 1.0, 0.0
    binary = (mask > 0).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(binary, 8)
    if count <= 1:
        return 0.0, 0.0, 1.0
    largest_id = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    largest = labels == largest_id
    total = int(np.count_nonzero(binary))
    component_fraction = float(np.count_nonzero(largest) / max(1, total))

    yy, xx = np.nonzero(largest)
    points = np.column_stack((xx, yy)).astype(np.float32)
    covariance = np.cov(points, rowvar=False) if len(points) > 1 else np.zeros((2, 2))
    eigenvalues = np.maximum(np.linalg.eigvalsh(covariance), 1e-6)
    elongation = float(np.sqrt(eigenvalues[-1] / eigenvalues[0]))

    border = np.zeros_like(binary, dtype=bool)
    border[[0, -1], :] = True
    border[:, [0, -1]] = True
    border_fraction = float(np.count_nonzero(largest & border) / max(1, np.count_nonzero(largest)))
    return elongation, component_fraction, border_fraction


def swimmer_reference(sample: Sample, scale: float = 1.8) -> Image.Image:
    """Clean square context crop for IP-Adapter; contains no preview boxes or captions."""
    image = cv2.imread(str(sample.image))
    x1, y1, x2, y2 = sample.bbox
    h, w = image.shape[:2]
    side = min(round(max(x2 - x1, y2 - y1) * scale), h, w)
    cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
    xa = int(np.clip(cx - side // 2, 0, w - side))
    ya = int(np.clip(cy - side // 2, 0, h - side))
    rgb = cv2.cvtColor(image[ya:ya + side, xa:xa + side], cv2.COLOR_BGR2RGB)
    return Image.fromarray(rgb)


def list_frames(frames_dir: Path) -> list[Path]:
    return sorted(p for p in frames_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))


# Swimwear as (lightness gain, a, b) in OpenCV 8-bit LAB (a = b = 128 is neutral).
GARMENTS = ((0.35, 128, 128), (0.50, 134, 106), (0.65, 128, 128), (1.10, 128, 128),
            (0.55, 112, 140), (0.75, 126, 108), (0.90, 142, 150))   # black, navy, grey, white, green, blue, tan


def recolor_garments(window: np.ndarray, mask: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Give the vivid warm pixels (vests: orange, yellow, red, pink) inside the mask another
    garment colour. Water is teal and unsaturated foam never matches, so only the person changes."""
    hsv = cv2.cvtColor(window, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    near = cv2.dilate(mask, np.ones((9, 9), np.uint8)) > 0
    vivid = (sat > 90) & (val > 90) & ((hue <= 48) | (hue >= 150)) & near
    if vivid.sum() < 30:
        return window
    gain, a, b = GARMENTS[int(rng.integers(len(GARMENTS)))]
    lab = cv2.cvtColor(window, cv2.COLOR_BGR2LAB).astype(np.float32)
    garment = lab.copy()
    garment[..., 0] = np.clip(lab[..., 0] * gain, 0, 255)
    garment[..., 1] = a + (lab[..., 1] - 128) * 0.2
    garment[..., 2] = b + (lab[..., 2] - 128) * 0.2
    recoloured = cv2.cvtColor(np.clip(garment, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
    alpha = cv2.GaussianBlur(vivid.astype(np.float32), (0, 0), 1.0)[..., None]
    return (recoloured * alpha + window * (1 - alpha)).astype(np.uint8)   # untouched where alpha = 0


def submerge_training_target(window: np.ndarray, background: np.ndarray, mask: np.ndarray,
                             rng: np.random.Generator, core: float, edge: float,
                             band: float) -> np.ndarray:
    """Blend genuine water back over a person so LoRA learns occlusion, not an overlay.

    A faint veil covers the body, edges are more submerged, and one irregular water band crosses
    the anatomy. Outside the silhouette the training image remains byte-for-byte unchanged.
    """
    binary = (mask > 0).astype(np.uint8)
    if not np.any(binary) or window.shape != background.shape:
        return window
    distance = cv2.distanceTransform(binary, cv2.DIST_L2, 5)
    radius = max(1.0, float(distance.max()))
    edge_weight = np.clip(1.0 - distance / max(1.0, radius * 0.55), 0.0, 1.0)

    height, width = binary.shape
    yy, xx = np.mgrid[:height, :width]
    angle = float(rng.uniform(0, np.pi))
    coordinate = xx * np.cos(angle) + yy * np.sin(angle)
    centre = float(rng.uniform(np.percentile(coordinate, 35), np.percentile(coordinate, 65)))
    wavelength = float(rng.uniform(max(16, width * 0.16), max(20, width * 0.30)))
    wobble = np.sin((xx * -np.sin(angle) + yy * np.cos(angle)) * (2 * np.pi / wavelength))
    band_width = float(rng.uniform(max(5, width * 0.025), max(9, width * 0.055)))
    water_band = np.exp(-0.5 * ((coordinate - centre - wobble * band_width) / band_width) ** 2)

    alpha = binary * np.clip(core + edge * edge_weight + band * water_band, 0.0, 0.78)
    alpha = cv2.GaussianBlur(alpha.astype(np.float32), (0, 0), 0.8)[..., None]
    result = window.astype(np.float32) * (1 - alpha) + background.astype(np.float32) * alpha
    result[mask == 0] = window[mask == 0]
    return np.clip(result, 0, 255).astype(np.uint8)


class SwimmerWindows(Dataset):
    """Square window around the swimmer plus its ellipse mask, both at image_size.

    Train mode jitters and augments; val mode is deterministic.
    """

    def __init__(self, samples: list[Sample], cfg: Config, train: bool) -> None:
        self.samples, self.cfg, self.train = samples, cfg, train
        self._masks: dict[Path, np.ndarray | None] = {}

    def __len__(self) -> int:
        return len(self.samples)

    def __getitem__(self, i: int) -> dict[str, torch.Tensor]:
        cfg, sample = self.cfg, self.samples[i]
        rng = np.random.default_rng() if self.train else np.random.default_rng(i)
        jitter = cfg.jitter if self.train else 0.0

        img = cv2.imread(str(sample.image))
        H, W = img.shape[:2]
        x1, y1, x2, y2 = sample.bbox
        w, h = x2 - x1, y2 - y1
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2

        side = max(w, h) / cfg.occupancy * (1 + rng.uniform(-jitter, jitter))
        side = int(min(round(side), H, W))
        cx += rng.uniform(-jitter, jitter) * side
        cy += rng.uniform(-jitter, jitter) * side
        x0 = int(np.clip(round(cx - side / 2), 0, W - side))
        y0 = int(np.clip(round(cy - side / 2), 0, H - side))

        window = img[y0:y0 + side, x0:x0 + side]
        k = cfg.image_size / side
        interp = cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC
        window = cv2.resize(window, (cfg.image_size, cfg.image_size), interpolation=interp)
        background = None
        background_path = cfg.test_frames_dir / sample.background
        if sample.background and background_path.is_file():
            clean = cv2.imread(str(background_path))
            if clean is not None and clean.shape == img.shape:
                background = cv2.resize(clean[y0:y0 + side, x0:x0 + side],
                                        (cfg.image_size, cfg.image_size), interpolation=interp)
        if sample.image not in self._masks:
            self._masks[sample.image] = sample_silhouette(sample, cfg, img)
        shape = self._masks[sample.image]
        if shape is None:
            subject_mask = ellipse_mask(cfg.image_size, ((cx - x0) * k, (cy - y0) * k),
                                        w * k, h * k, cfg.mask_pad)
        else:
            full_mask = np.zeros((H, W), np.uint8)
            full_mask[y1:y2, x1:x2] = shape
            subject_mask = cv2.resize(full_mask[y0:y0 + side, x0:x0 + side],
                                      (cfg.image_size, cfg.image_size), interpolation=cv2.INTER_NEAREST)

        if self.train and rng.random() < cfg.recolor_prob:
            window = recolor_garments(window, subject_mask, rng)
        if background is not None:
            window = submerge_training_target(window, background, subject_mask, rng,
                                               cfg.training_core_submersion,
                                               cfg.training_edge_submersion,
                                               cfg.training_band_submersion)
        mask = interaction_mask(subject_mask, cfg.interaction_pad)
        if self.train and cfg.augment:
            if rng.random() < 0.5:
                window, mask = window[:, ::-1], mask[:, ::-1]
            turns = int(rng.integers(4))
            window, mask = np.rot90(window, turns), np.rot90(mask, turns)

        rgb = cv2.cvtColor(np.ascontiguousarray(window), cv2.COLOR_BGR2RGB)
        pixels = torch.from_numpy(rgb).permute(2, 0, 1).float() / 127.5 - 1.0
        mask = torch.from_numpy(np.ascontiguousarray(mask) > 0).float()[None]
        return {"pixels": pixels, "mask": mask}
