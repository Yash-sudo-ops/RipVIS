"""
Main Pipeline Orchestrator for Synthetic Rip-Current Swimmer Generation.
Delivers ultra-sharp, high-definition swimmer imprinting in aerial drone footage (280px - 330px+).
"""

from pathlib import Path
from typing import List, Dict, Any, Optional
import os
import random
import cv2
import numpy as np

from config import config
from src.datasets.ripvis_loader import RipVISDatasetLoader
from src.datasets.seadrones_loader import SeaDronesSeeLoader
from src.generators.water_mask import WaterRegionDetector
from src.generators.perfect_reference_imprinter import PerfectReferenceImprinter


class SyntheticPipelineOrchestrator:
    """Orchestrates end-to-end photorealistic synthesis of swimmers in rip-current drone footage."""

    def __init__(
        self,
        output_dir: Path = config.OUTPUT_DIR,
    ):
        self.output_dir = output_dir
        self.synthetic_img_dir = output_dir / "synthetic_images"
        self.preview_dir = output_dir / "previews"
        self.synthetic_img_dir.mkdir(parents=True, exist_ok=True)
        self.preview_dir.mkdir(parents=True, exist_ok=True)

        self.ripvis_loader = RipVISDatasetLoader()
        self.seadrones_loader = SeaDronesSeeLoader()
        self.water_detector = WaterRegionDetector()

    def run_synthesis(
        self,
        num_samples: int = 10,
        seed: int = 42,
    ) -> List[Dict[str, Any]]:
        """
        Executes ultra-sharp synthesis across diverse rip-current frames with 280px - 330px+ swimmer scale.
        """
        rng = random.Random(seed)
        bg_paths = self.ripvis_loader.get_background_frame_paths(seed=seed)
        swimmer_crops = self.seadrones_loader.load_crops(seed=seed)

        if not bg_paths or not swimmer_crops:
            print("[Pipeline] Error: Missing background or crop data.")
            return []

        results = []
        for i in range(num_samples):
            bg_p = rng.choice(bg_paths)
            crop_item = rng.choice(swimmer_crops)

            bg_bgr = cv2.imread(str(bg_p))
            crop_bgr = cv2.imread(crop_item["crop_path"])

            if bg_bgr is None or crop_bgr is None:
                continue

            h, w = bg_bgr.shape[:2]
            cx, cy = self.water_detector.sample_valid_water_location(bg_bgr, (w, h))

            # Full-HD 280px - 330px+ rendering scale
            row_frac = float(cy) / float(h)
            target_scale_px = int(280 + row_frac * (330 - 280))
            sun_deg = float(rng.choice([30, 45, 60, 120, 135]))

            full_syn_bgr, preview_bgr, bbox = PerfectReferenceImprinter.imprint_sample(
                bg_bgr=bg_bgr,
                crop_bgr=crop_bgr,
                center_xy=(cx, cy),
                render_scale_px=target_scale_px,
                sun_deg=sun_deg,
            )

            out_img_path = self.synthetic_img_dir / f"synthetic_swimmer_{i:05d}.jpg"
            out_prev_path = self.preview_dir / f"comparison_preview_{i:05d}.jpg"

            cv2.imwrite(str(out_img_path), full_syn_bgr, [cv2.IMWRITE_JPEG_QUALITY, 100])
            cv2.imwrite(str(out_prev_path), preview_bgr, [cv2.IMWRITE_JPEG_QUALITY, 100])

            record = {
                "sample_id": i,
                "background_file": bg_p.name,
                "crop_file": crop_item["filename"],
                "synthetic_path": str(out_img_path),
                "preview_path": str(out_prev_path),
                "bbox": bbox,
                "scale_px": target_scale_px,
            }
            results.append(record)
            print(f"[Pipeline] Generated 280px+ Ultra-Sharp Sample #{i:02d} -> {out_prev_path.name}")

        return results
