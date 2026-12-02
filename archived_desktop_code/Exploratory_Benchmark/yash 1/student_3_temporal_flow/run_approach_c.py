"""Approach C: a reviewed SeaDronesSee swimmer tracked through RipVIS frames."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List
import json
import sys

import cv2
import numpy as np

sys.path.append(str(Path(__file__).resolve().parent.parent))
from config import config
from data.seadrone_bank import reviewed_records
from student_1_physics_compositing.reviewed_compositor import composite_reviewed_swimmer
from student_1_physics_compositing.run_approach_a import _calm_center


def run_approach_c(num_clips: int = 5, clip_len: int = 15, seed: int = 42) -> List[Dict[str, Any]]:
    if num_clips != 5:
        raise RuntimeError("This reviewed pilot is locked to exactly 5 clips; bulk generation requires approval")
    source_manifest = config.STUDENT_1_OUTPUTS / "seadrone_reference_pilot_5" / "approach_a_manifest.json"
    if not source_manifest.is_file():
        raise RuntimeError(f"Run the five-image Approach A pilot first: {source_manifest}")
    source_rows = json.loads(source_manifest.read_text(encoding="utf-8"))["samples"]
    by_crop = {row["crop_path"]: row for row in reviewed_records("train")}
    sequences = sorted(config.RIPVIS_DATASET_DIR.glob("video_*_frames"))
    if not sequences:
        raise RuntimeError(f"No RipVIS frame sequences below {config.RIPVIS_DATASET_DIR}")

    out = config.STUDENT_3_OUTPUTS / "seadrone_temporal_pilot_5"
    video_dir, frame_dir, label_dir, preview_dir = (out / x for x in ("videos", "frames", "labels", "previews"))
    for directory in (video_dir, frame_dir, label_dir, preview_dir):
        directory.mkdir(parents=True, exist_ok=True)

    rng = np.random.default_rng(seed)
    records = []
    for clip_idx, source_row in enumerate(source_rows):
        source = by_crop.get(source_row["source_crop"])
        if source is None:
            raise RuntimeError(f"Temporal source is not in reviewed SeaDronesSee train bank: {source_row['source_crop']}")
        crop = cv2.imread(source_row["source_crop"])
        extent = int(source_row["target_extent_px"])
        chosen = None
        for seq_offset in range(len(sequences)):
            seq = sequences[(seed + clip_idx * 13 + seq_offset) % len(sequences)]
            paths = sorted(list(seq.glob("*.jpg")) + list(seq.glob("*.png")))
            if len(paths) < clip_len:
                continue
            start = int(rng.integers(0, len(paths) - clip_len + 1))
            window = paths[start:start+clip_len]
            first = cv2.imread(str(window[0]))
            if first is None:
                continue
            try:
                center = _calm_center(first, extent, seed + clip_idx * 100 + seq_offset)
            except RuntimeError:
                continue
            chosen = (seq, window, center)
            break
        if chosen is None:
            raise RuntimeError(f"No calm RipVIS temporal window found for clip {clip_idx}")
        seq, paths, (start_x, start_y) = chosen
        angle = float(rng.uniform(-np.pi, np.pi)); speed = float(rng.uniform(.8, 1.8))
        dx, dy = np.cos(angle) * speed, np.sin(angle) * speed
        frames, tracks = [], []
        for frame_idx, path in enumerate(paths):
            background = cv2.imread(str(path))
            center = (round(start_x + dx * frame_idx), round(start_y + dy * frame_idx))
            generated, bbox, debug = composite_reviewed_swimmer(
                background, crop, source["mask"], center, extent,
                contact_strength=1.15, detail_restore=.58)
            x, y, w, h = bbox; ih, iw = generated.shape[:2]
            name = f"approach_c_clip_{clip_idx:03d}_frame_{frame_idx:03d}"
            image_path, label_path = frame_dir / f"{name}.jpg", label_dir / f"{name}.txt"
            cv2.imwrite(str(image_path), generated, [cv2.IMWRITE_JPEG_QUALITY, 96])
            label_path.write_text(f"0 {(x+w/2)/iw:.6f} {(y+h/2)/ih:.6f} {w/iw:.6f} {h/ih:.6f}\n")
            frames.append(generated); tracks.append({"frame_index":frame_idx,"bbox_xywh":[x,y,w,h],"center":list(center)})
        video_path = video_dir / f"approach_c_clip_{clip_idx:03d}.mp4"
        writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"mp4v"), 12,
                                 (frames[0].shape[1], frames[0].shape[0]))
        for frame in frames: writer.write(frame)
        writer.release()
        representative = frames[len(frames)//2].copy(); points=[tuple(t["center"]) for t in tracks]
        for j in range(1,len(points)): cv2.line(representative,points[j-1],points[j],(0,255,255),2)
        preview_path = preview_dir / f"approach_c_clip_{clip_idx:03d}_trajectory.jpg"
        cv2.imwrite(str(preview_path), representative, [cv2.IMWRITE_JPEG_QUALITY, 94])
        records.append({"clip_id":clip_idx,"approach":"C_temporal_reviewed_person",
                        "video_path":str(video_path),"preview_path":str(preview_path),
                        "representative_frame":str(frame_dir/f"approach_c_clip_{clip_idx:03d}_frame_{clip_len//2:03d}.jpg"),
                        "representative_label":str(label_dir/f"approach_c_clip_{clip_idx:03d}_frame_{clip_len//2:03d}.txt"),
                        "num_frames":len(frames),"source_video":seq.name,
                        "source_crop":source_row["source_crop"],"source_sequence":source_row["source_sequence"],
                        "target_extent_px":extent,"tracks":tracks})
        print(f"[Approach C] clip={clip_idx} sequence={seq.name} frames={len(frames)} extent={extent}px")
    manifest = out / "approach_c_manifest.json"
    manifest.write_text(json.dumps(records,indent=2))
    print(f"[Approach C] wrote {len(records)} clips and {manifest}")
    return records


if __name__ == "__main__":
    run_approach_c(num_clips=5, clip_len=15)
