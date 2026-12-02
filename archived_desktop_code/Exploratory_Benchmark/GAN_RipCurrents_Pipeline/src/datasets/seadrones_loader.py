"""
Dataset Loader for SeaDronesSee High-Resolution Human Swimmer Crops.
Exclusively loads validated human swimmer crops (crop_219xx, crop_220xx, crop_148xx).
"""

from pathlib import Path
from typing import List, Dict, Any, Optional
import os
import random
from config import config


class SeaDronesSeeLoader:
    """Loads verified human swimmer crops from SeaDronesSee dataset."""

    def __init__(self, crops_dir: Path = config.CROPS_DIR):
        self.crops_dir = crops_dir
        self._cached_crops: Optional[List[Dict[str, Any]]] = None

    def load_crops(self, limit: Optional[int] = None, seed: int = config.SEED) -> List[Dict[str, Any]]:
        """Loads verified human swimmer crops."""
        if self._cached_crops is not None:
            crops = self._cached_crops.copy()
        else:
            crops = []
            # High-resolution human swimmer crops
            all_files = sorted(self.crops_dir.glob("*.png"))
            for p in all_files:
                name = p.name
                # Only include human swimmer series (exclude boat crop_232xx series)
                if name.startswith("crop_219") or name.startswith("crop_220") or name.startswith("crop_148"):
                    crops.append({
                        "crop_path": str(p),
                        "filename": name,
                        "category": "swimmer",
                    })

            self._cached_crops = crops
            print(f"[SeaDronesSee] Loaded {len(crops)} high-resolution human swimmer crops.")

        rng = random.Random(seed)
        rng.shuffle(crops)

        if limit is not None:
            return crops[:limit]
        return crops
