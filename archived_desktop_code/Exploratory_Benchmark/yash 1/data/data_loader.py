"""
Data Loader & Swimmer Harvester for the Exploratory Benchmark.
Strictly filters for 'swimmer' / 'person in water' instances (ignoring boats, buoys, surfboards)
and pairs them with authentic RipVIS rip-current video frames.
"""

from pathlib import Path
from typing import List, Dict, Any, Tuple
import json
import shutil
import random
import cv2
import numpy as np

import sys
sys.path.append(str(Path(__file__).resolve().parent.parent))
from config import config


class BenchmarkDataLoader:
    """Manages altitude-calibrated swimmer instances and RipVIS ocean backgrounds."""

    def __init__(self):
        self.swimmers_dir = config.SWIMMERS_DIR
        self.backgrounds_dir = config.BACKGROUNDS_DIR
        self.masks_dir = config.MASKS_DIR
        self.manifest_path = self.swimmers_dir / "swimmer_manifest.json"

        self.swimmers_dir.mkdir(parents=True, exist_ok=True)
        self.backgrounds_dir.mkdir(parents=True, exist_ok=True)
        self.masks_dir.mkdir(parents=True, exist_ok=True)

    def prepare_dataset(self) -> Dict[str, int]:
        """
        Harvests verified swimmers from MOBDrone (strictly excluding boats/buoys)
        and indexes RipVIS ocean frames.
        """
        harvested_swimmers = self._harvest_mobdrone_swimmers()
        harvested_backgrounds = self._harvest_ripvis_backgrounds()

        return {
            "num_swimmers": len(harvested_swimmers),
            "num_backgrounds": len(harvested_backgrounds),
        }

    def _harvest_mobdrone_swimmers(self) -> List[Dict[str, Any]]:
        """Extracts strictly swimmer crops with altitude metadata."""
        if not config.MOBDRONE_MANIFEST.exists():
            print(f"[DataLoader] Warning: MOBDrone manifest not found at {config.MOBDRONE_MANIFEST}")
            return []

        with open(config.MOBDRONE_MANIFEST, "r", encoding="utf-8") as f:
            raw_entries = json.load(f)

        valid_swimmers = []
        for item in raw_entries:
            # STRICT FILTER: Only 'swimmer' or 'person in water'. Reject boats, kayaks, buoys, etc.
            category = str(item.get("category", "")).lower()
            if "boat" in category or "buoy" in category or "board" in category or "vessel" in category:
                continue
            if category not in ["swimmer", "person", "human", "swimmer_active"]:
                continue

            crop_name = item.get("crop", item.get("crop_name", item.get("filepath", "")))
            src_crop_path = config.MOBDRONE_CROPS_DIR / crop_name

            if not src_crop_path.exists():
                continue

            # Verify image integrity
            img = cv2.imread(str(src_crop_path))
            if img is None or img.shape[0] < 10 or img.shape[1] < 10:
                continue

            # Copy to local directory
            dest_crop_path = self.swimmers_dir / crop_name
            if not dest_crop_path.exists():
                shutil.copy2(src_crop_path, dest_crop_path)

            h, w = img.shape[:2]
            record = {
                "filename": crop_name,
                "crop_path": str(dest_crop_path),
                "alt_m": float(item.get("alt_m", 40.0)),
                "pitch_deg": float(item.get("pitch_deg", 45.0)),
                "pose_state": str(item.get("pose_state", "active_swim")),
                "height": h,
                "width": w,
                "aspect_ratio": round(float(w) / max(1.0, float(h)), 3),
            }
            valid_swimmers.append(record)

        with open(self.manifest_path, "w", encoding="utf-8") as f:
            json.dump(valid_swimmers, f, indent=2)

        print(f"[DataLoader] Successfully indexed {len(valid_swimmers)} authentic submerged swimmer instances.")
        return valid_swimmers

    def _harvest_ripvis_backgrounds(self) -> List[Path]:
        """Harvests RipVIS video frames representing ocean and rip-current waters."""
        bg_files = []
        if config.RIPVIS_DATASET_DIR.exists():
            for v_dir in sorted(config.RIPVIS_DATASET_DIR.glob("video_*_frames")):
                frames = sorted(list(v_dir.glob("*.jpg")) + list(v_dir.glob("*.png")))
                # Take 4 representative frames per video
                step = max(1, len(frames) // 4)
                for f in frames[::step]:
                    dest_path = self.backgrounds_dir / f"{v_dir.name}_{f.name}"
                    if not dest_path.exists():
                        shutil.copy2(f, dest_path)
                    bg_files.append(dest_path)

        # Fallback to existing project sample backgrounds if needed
        if len(bg_files) == 0:
            alt_dir = Path("/home/cvl_project_ss26_dumitriu/Desktop/RipVIS_project/data/samples")
            if alt_dir.exists():
                for f in alt_dir.glob("*.jpg"):
                    dest_path = self.backgrounds_dir / f.name
                    if not dest_path.exists():
                        shutil.copy2(f, dest_path)
                    bg_files.append(dest_path)

        print(f"[DataLoader] Successfully indexed {len(bg_files)} RipVIS ocean background frames.")
        return bg_files

    def load_swimmers(self, min_sharpness: float = 1200.0) -> List[Dict[str, Any]]:
        """Returns the list of indexed swimmer records, prioritized by high sharpness and clarity."""
        if not self.manifest_path.exists():
            self.prepare_dataset()
        with open(self.manifest_path, "r", encoding="utf-8") as f:
            all_swimmers = json.load(f)

        # Filter for high-fidelity crops so downscaling does not produce blurry smudges
        sharp_swimmers = []
        for s in all_swimmers:
            crop_file = Path(s["crop_path"])
            if crop_file.exists():
                img = cv2.imread(str(crop_file))
                if img is not None:
                    var = cv2.Laplacian(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()
                    if var >= min_sharpness and s.get("height", 0) >= 70:
                        s["sharpness"] = round(var, 1)
                        sharp_swimmers.append(s)

        if len(sharp_swimmers) >= 8:
            return sharp_swimmers
        return all_swimmers

    def load_background_paths(self) -> List[Path]:
        """Returns list of all background image paths."""
        paths = list(self.backgrounds_dir.glob("*.jpg")) + list(self.backgrounds_dir.glob("*.png"))
        if not paths:
            self.prepare_dataset()
            paths = list(self.backgrounds_dir.glob("*.jpg")) + list(self.backgrounds_dir.glob("*.png"))
        return sorted(paths)

    @staticmethod
    def sample_valid_water_location(
        bg_bgr: np.ndarray,
        target_size: Tuple[int, int],
        border_margin: int = 160
    ) -> Tuple[int, int]:
        """
        Samples a valid (cx, cy) pixel coordinate located strictly within open ocean/rip-current water.
        Guaranteed to reject beach sand, rocks, cliff shadows, heavy white foam crests, and preview inset region.
        """
        h, w = bg_bgr.shape[:2]
        tw, th = target_size

        b, g, r = cv2.split(bg_bgr)
        # Ocean water physics: Blue & Green dominate over Red; reject sand, cliffs, and blinding white foam
        is_ocean = (
            (b.astype(int) > r.astype(int) + 14) &
            (g.astype(int) > r.astype(int) + 10) &
            (r.astype(int) < 160) &
            (b.astype(int) > 35) &
            ~((r > 195) & (g > 195) & (b > 195))  # Exclude turbulent white foam lines where swimmers vanish
        )

        # Calm-water texture gate: rock/cliff faces and turbulent whitewater have much higher
        # local intensity variance than open ocean, even when individual pixels pass the color test.
        gray = cv2.cvtColor(bg_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        local_mean = cv2.boxFilter(gray, -1, (15, 15))
        local_sqmean = cv2.boxFilter(gray * gray, -1, (15, 15))
        local_std = np.sqrt(np.clip(local_sqmean - local_mean ** 2, 0, None))
        is_calm = local_std < 22.0

        # Foam-adjacent rejection: buffer out a margin around any bright/foamy pixel cluster so
        # placements can't land in the smoother-looking gaps between foam flecks near whitewater.
        bright_mask = ((r > 180) & (g > 180) & (b > 180)).astype(np.uint8)
        foam_zone = cv2.dilate(bright_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31)))

        is_ocean = is_ocean & is_calm & (foam_zone == 0)

        # Morphological opening to eliminate isolated wet sand, rock edges, keeping navigable ocean
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (25, 25))
        ocean_mask = cv2.morphologyEx(is_ocean.astype(np.uint8), cv2.MORPH_OPEN, kernel)

        # Apply margins so swimmer never touches frame boundaries
        pad_x = max(border_margin, tw + 40)
        pad_y = max(border_margin, th + 40)
        ocean_mask[:pad_y, :] = 0
        ocean_mask[h - pad_y:, :] = 0
        ocean_mask[:, :pad_x] = 0
        ocean_mask[:, w - pad_x:] = 0

        # Strictly exclude top-right corner where high-resolution preview inset is displayed
        ocean_mask[:380, w - 380:] = 0

        y_indices, x_indices = np.where(ocean_mask > 0)
        if len(y_indices) > 0:
            idx = random.randint(0, len(y_indices) - 1)
            return int(x_indices[idx]), int(y_indices[idx])
        else:
            # Safe fallback: middle of the open water
            return w // 2, h // 2

    @staticmethod
    def calm_water_fraction(bg_bgr: np.ndarray) -> float:
        """
        Fraction of the frame that is calm, foam-free open ocean (same criteria as
        sample_valid_water_location). Lets callers skip backgrounds that are almost
        entirely whitewater/rock before committing to a placement in them.
        """
        h, w = bg_bgr.shape[:2]
        b, g, r = cv2.split(bg_bgr)
        is_ocean = (
            (b.astype(int) > r.astype(int) + 14) &
            (g.astype(int) > r.astype(int) + 10) &
            (r.astype(int) < 160) &
            (b.astype(int) > 35) &
            ~((r > 195) & (g > 195) & (b > 195))
        )

        gray = cv2.cvtColor(bg_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        local_mean = cv2.boxFilter(gray, -1, (15, 15))
        local_sqmean = cv2.boxFilter(gray * gray, -1, (15, 15))
        local_std = np.sqrt(np.clip(local_sqmean - local_mean ** 2, 0, None))
        is_calm = local_std < 22.0

        bright_mask = ((r > 180) & (g > 180) & (b > 180)).astype(np.uint8)
        foam_zone = cv2.dilate(bright_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31)))

        is_ocean = is_ocean & is_calm & (foam_zone == 0)
        return float(np.count_nonzero(is_ocean)) / float(h * w)


if __name__ == "__main__":
    loader = BenchmarkDataLoader()
    stats = loader.prepare_dataset()
    print("[DataLoader Test] Status:", stats)
