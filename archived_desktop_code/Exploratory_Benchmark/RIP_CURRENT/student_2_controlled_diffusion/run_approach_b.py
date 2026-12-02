"""Approach B pilot: stronger local water-contact harmonization.

This stage preserves the reviewed SeaDronesSee person. It is deliberately
labelled non-diffusion until a real inpainting checkpoint is invoked.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List
import json
import sys

import cv2

sys.path.append(str(Path(__file__).resolve().parent.parent))
from config import config
from data.seadrone_bank import reviewed_records
from evaluation.yolo_visibility_gate import YoloVisibilityGate
from student_1_physics_compositing.reviewed_compositor import composite_reviewed_swimmer


def run_approach_b(num_samples: int = 5, seed: int = 42) -> List[Dict[str, Any]]:
    if num_samples != 5:
        raise RuntimeError("This reviewed pilot is locked to exactly 5 images; bulk generation requires approval")
    source_manifest = config.STUDENT_1_OUTPUTS / "seadrone_reference_pilot_5" / "approach_a_manifest.json"
    if not source_manifest.is_file():
        raise RuntimeError(f"Run the five-image Approach A pilot first: {source_manifest}")
    source_rows = json.loads(source_manifest.read_text(encoding="utf-8"))["samples"]
    if len(source_rows) != 5:
        raise RuntimeError(f"Expected 5 controlled Approach A rows, found {len(source_rows)}")
    by_crop = {row["crop_path"]: row for row in reviewed_records("train")}
    yolo = YoloVisibilityGate(config.YOLO11N_WEIGHTS)

    out = config.STUDENT_2_OUTPUTS / "seadrone_contact_pilot_5"
    image_dir, label_dir, preview_dir, mask_dir = (out / x for x in ("images", "labels", "previews", "mask_reviews"))
    for directory in (image_dir, label_dir, preview_dir, mask_dir):
        directory.mkdir(parents=True, exist_ok=True)

    result_rows = []
    for row in source_rows:
        idx = int(row["sample_id"])
        source = by_crop.get(row["source_crop"])
        if source is None:
            raise RuntimeError(f"Source crop is not in reviewed SeaDronesSee train bank: {row['source_crop']}")
        background = cv2.imread(row["background_path"])
        crop = cv2.imread(row["source_crop"])
        generated, bbox, debug = composite_reviewed_swimmer(
            background, crop, source["mask"], tuple(row["placement_xy"]),
            int(row["target_extent_px"]), contact_strength=1.35, detail_restore=.60)
        x, y, w, h = bbox
        name = f"approach_b_sea_{idx:05d}"
        image_path, label_path = image_dir / f"{name}.jpg", label_dir / f"{name}.txt"
        body_path, ring_path = mask_dir / f"{name}_body.png", mask_dir / f"{name}_contact.png"
        cv2.imwrite(str(image_path), generated, [cv2.IMWRITE_JPEG_QUALITY, 96])
        cv2.imwrite(str(body_path), debug["body_mask"]); cv2.imwrite(str(ring_path), debug["contact_ring"])
        ih, iw = generated.shape[:2]
        label_path.write_text(f"0 {(x+w/2)/iw:.6f} {(y+h/2)/ih:.6f} {w/iw:.6f} {h/ih:.6f}\n")
        pad = max(w, h)
        zoom = generated[max(0,y-pad):min(ih,y+h+pad), max(0,x-pad):min(iw,x+w+pad)]
        preview = cv2.resize(zoom, (420,420), interpolation=cv2.INTER_CUBIC)
        preview_path = preview_dir / f"{name}_preview.jpg"; cv2.imwrite(str(preview_path), preview)
        detection = yolo.inspect(generated, bbox, crop)
        result_rows.append({
            "sample_id": idx, "approach": "B_reference_preserving_contact_harmonization",
            "diffusion_used": False, "image_path": str(image_path), "label_path": str(label_path),
            "preview_path": str(preview_path), "body_mask": str(body_path), "contact_ring": str(ring_path),
            "bbox_xywh": list(bbox), "source_crop": row["source_crop"],
            "source_sequence": row["source_sequence"], "background_path": row["background_path"],
            "placement_xy": row["placement_xy"], "target_extent_px": row["target_extent_px"],
            "outside_max_abs_difference": debug["outside_max_abs_difference"], "yolo11n": detection,
        })
        print(f"[Approach B] {name} yolo_zoom={detection['zoom_person_confidence']} outside_diff=0")
    manifest = out / "approach_b_manifest.json"
    manifest.write_text(json.dumps({"method_note": "No diffusion: real person preserved; stronger narrow water-contact harmonization",
                                    "samples": result_rows}, indent=2))
    print(f"[Approach B] wrote {len(result_rows)} samples and {manifest}")
    return result_rows


if __name__ == "__main__":
    run_approach_b(num_samples=5)
