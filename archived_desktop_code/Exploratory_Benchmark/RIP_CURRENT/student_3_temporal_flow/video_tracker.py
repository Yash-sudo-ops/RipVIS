"""
Temporal Flow-Guided Video Swimmer Trajectory Engine (Approach C).
Synthesizes temporally coherent swimmer movement through consecutive RipVIS video frames.
Directly matches the Video Instance Segmentation (VIS) core of the RipVIS benchmark.
"""

from typing import List, Dict, Tuple, Any, Optional
from pathlib import Path
import random
import cv2
import numpy as np

from student_1_physics_compositing.submersion_engine import PhysicalSubmersionEngine


class TemporalVideoTracker:
    """Simulates realistic hydrodynamic drift and trajectory tracking across consecutive video frames."""

    @staticmethod
    def simulate_rip_current_trajectory(
        start_xy: Tuple[int, int],
        num_frames: int = 24,
        speed_px_per_frame: float = 2.2,
        flow_angle_deg: float = -90.0,  # Typically offshore (upward in nadir beach view)
        turbulence: float = 0.4
    ) -> List[Tuple[int, int]]:
        """
        Generates a physically plausible drift path along a rip current neck.
        """
        trajectory = []
        cx, cy = float(start_xy[0]), float(start_xy[1])
        rad = np.deg2rad(flow_angle_deg)

        vx = speed_px_per_frame * np.cos(rad)
        vy = speed_px_per_frame * np.sin(rad)

        for _ in range(num_frames):
            # Drift with slight water turbulence jitter
            cx += vx + random.gauss(0, turbulence)
            cy += vy + random.gauss(0, turbulence)
            trajectory.append((int(cx), int(cy)))

        return trajectory

    @classmethod
    def synthesize_video_clip(
        cls,
        frame_paths: List[Path],
        swimmer_crop_bgr: np.ndarray,
        target_height_px: int = 38,
        out_video_path: Optional[Path] = None,
        fps: int = 15
    ) -> Tuple[List[np.ndarray], List[Dict[str, Any]]]:
        """
        Synthesizes a swimmer moving coherently across a sequence of consecutive RipVIS frames.
        Returns:
            frames (List[np.ndarray]): Synthesized video frames.
            track_records (List[Dict[str, Any]]): Frame-by-frame tracking bboxes.
        """
        num_frames = len(frame_paths)
        first_frame = cv2.imread(str(frame_paths[0]))
        if first_frame is None:
            return [], []

        h, w = first_frame.shape[:2]
        crop_h, crop_w = swimmer_crop_bgr.shape[:2]
        aspect = crop_w / max(1, crop_h)
        tw = max(12, int(target_height_px * aspect))
        th = max(16, target_height_px)

        # Initial location in water (lower-middle section of rip current)
        init_cx = random.randint(int(w * 0.35), int(w * 0.65))
        init_cy = random.randint(int(h * 0.50), int(h * 0.75))

        trajectory = cls.simulate_rip_current_trajectory(
            start_xy=(init_cx, init_cy),
            num_frames=num_frames,
            speed_px_per_frame=random.uniform(1.8, 3.2),
            flow_angle_deg=random.uniform(-110, -70)
        )

        synthesized_frames = []
        track_records = []

        for f_idx, (f_path, (cx, cy)) in enumerate(zip(frame_paths, trajectory)):
            frame_bgr = cv2.imread(str(f_path))
            if frame_bgr is None:
                continue

            # Composite with optical water column extinction & wave occlusion
            composite_frame, bbox = PhysicalSubmersionEngine.composite_submerged_swimmer(
                bg_bgr=frame_bgr,
                crop_bgr=swimmer_crop_bgr,
                center_xy=(cx, cy),
                target_height_px=target_height_px,
                submersion_ratio=0.82
            )

            synthesized_frames.append(composite_frame)
            track_records.append({
                "frame_index": f_idx,
                "bbox": bbox,
                "center": (cx, cy),
                "height_px": target_height_px,
                "width_px": tw
            })

        # Export .mp4 if output path is provided
        if out_video_path is not None and len(synthesized_frames) > 0:
            out_video_path.parent.mkdir(parents=True, exist_ok=True)
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            writer = cv2.VideoWriter(str(out_video_path), fourcc, fps, (w, h))
            for f in synthesized_frames:
                writer.write(f)
            writer.release()

        return synthesized_frames, track_records
