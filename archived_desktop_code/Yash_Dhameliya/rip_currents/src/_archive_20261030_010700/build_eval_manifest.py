"""Frozen 20-case evaluation manifest for swimmer-inpainting comparisons.

Every case fixes the RipVIS frame, placement, swimmer length, pose text and seed,
so two pipelines (or two LoRAs) can be compared on identical inputs.  Nothing is
hardcoded to one spot or one mask.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from config import Config
from placement import find_water_spot
from sdxl_native_inpaint_smoke import DIVERSE_SCENE_PROMPT, EXACT_DIVERSE_POSE_TEXTS

LENGTHS = (38, 46, 54, 62, 70, 78, 86, 90)     # swimmer length in px at 1920 wide
FRAME_OFFSETS = ((0, 2, 4), (0, 2, 4), (0, 2, 4), (0, 2, 4),
                 (1, 3), (1, 3), (1, 3), (1, 3))   # 20 frames over 8 videos


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=20261026)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    cfg = Config()
    frames = sorted(p for p in cfg.test_frames_dir.glob("*")
                    if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
    videos: dict[str, list[Path]] = {}
    for path in frames:
        videos.setdefault(path.name.split("_frames_")[0], []).append(path)
    cases = []
    for video_index, (video, paths) in enumerate(sorted(videos.items())):
        for offset in FRAME_OFFSETS[video_index % len(FRAME_OFFSETS)]:
            case_id = len(cases)
            length = LENGTHS[case_id % len(LENGTHS)]
            frame = cv2.imread(str(paths[offset % len(paths)]))
            spot = None
            for attempt in range(40):
                rng = np.random.default_rng(args.seed + 1000 * case_id + attempt)
                spot = find_water_spot(frame, length, rng, cfg.edge_margin)
                if spot is not None:
                    break
            if spot is None:
                raise RuntimeError(f"no calm-water placement for {paths[offset % len(paths)].name}")
            pose_name, pose_text = EXACT_DIVERSE_POSE_TEXTS[case_id % len(EXACT_DIVERSE_POSE_TEXTS)]
            cases.append({
                "case": case_id, "video": video, "frame": paths[offset % len(paths)].name,
                "center": list(spot), "swimmer_length_px": length,
                "pose_name": pose_name, "prompt": f"{pose_text}. {DIVERSE_SCENE_PROMPT}",
                "seed": args.seed + case_id, "mask_seed": args.seed + 500 + case_id,
            })
    args.output.mkdir(parents=True)
    (args.output / "manifest.json").write_text(json.dumps({
        "frames_dir": str(cfg.test_frames_dir), "occupancy": cfg.occupancy,
        "generation_size": 1024, "cases": cases}, indent=2) + "\n")
    print(f"[manifest] {len(cases)} cases over {len(videos)} videos -> {args.output}")


if __name__ == "__main__":
    main()
