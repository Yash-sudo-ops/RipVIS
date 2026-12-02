"""
RipVIS Dataset Loader.
Indexes and retrieves 100% top-down aerial drone beach and rip-current background frames.
"""

from pathlib import Path
from typing import Any, Optional
import random
from config import config
from src.datasets.base import BaseDatasetLoader


class RipVISDatasetLoader(BaseDatasetLoader):
    """Handler for RipVIS beach and rip current top-down aerial drone background frames."""

    # Curated 100% pure top-down aerial beach drone videos (Direct 90-degree nadir perspective, zero horizon, zero sky)
    TARGET_AERIAL_FOLDERS = [
        "video_19_frames",
        "video_20_frames",
        "video_21_frames",
        "video_22_frames",
        "video_29_frames",
    ]

    def __init__(self, dataset_dir: Path | None = None) -> None:
        super().__init__("RipVIS")
        self.dataset_dir = dataset_dir or config.RIPVIS_DATASET_DIR
        self._cached_frames: Optional[list[Path]] = None

    def get_background_frame_paths(self, limit: int | None = None, seed: int = 42) -> list[Path]:
        """Collect top-down aerial drone beach frames."""
        if self._cached_frames is not None:
            all_frames = self._cached_frames.copy()
        else:
            all_frames: list[Path] = []
            
            for folder_name in self.TARGET_AERIAL_FOLDERS:
                v_dir = self.dataset_dir / folder_name
                if v_dir.exists():
                    frames = sorted(v_dir.glob("*.jpg"))
                    all_frames.extend(frames)

            self._cached_frames = all_frames
            print(f"[{self.name}] Loaded {len(all_frames)} pure top-down beach frames from {len(self.TARGET_AERIAL_FOLDERS)} drone videos.")

        if limit is not None and limit < len(all_frames):
            rng = random.Random(seed)
            all_frames = rng.sample(all_frames, limit)

        return all_frames

    def load_items(self, limit: int | None = None) -> list[dict[str, Any]]:
        frames = self.get_background_frame_paths(limit=limit)
        return [{"frame_path": str(f), "name": f.name, "parent": f.parent.name} for f in frames]
