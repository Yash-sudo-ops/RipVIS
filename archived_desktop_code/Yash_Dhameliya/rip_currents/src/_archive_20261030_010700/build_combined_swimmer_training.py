"""Build a non-destructive, annotated real-swimmer training snapshot.

The Desktop photos are *auxiliary* pose/refraction examples, not labels for
drone-scale ocean partial submersion. Original files and prior audits are not
changed. Bounding boxes were visually reviewed after offline pose detection.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image, ImageOps


AUDITS = (
    "seadronessee_single_highres_review_20261008",
    "diverse_sharp_submerged_pose_v1_20261016",
)
# Source audit index -> (person xyxy in native pixels, accurate image caption,
# contribution). Pool examples deliberately remain a small minority.
AUXILIARY = {
    0: ((157, 253, 1072, 872),
        "Overhead photograph of one butterfly stroke swimmer in a pool, both arms swept outward, water splash across the upper body, legs below the surface.",
        "butterfly_pose_and_surface_splash"),
    20: ((138, 290, 378, 679),
         "High overhead photograph of one prone swimmer in clear turquoise open water, one arm forward, the body and legs visible through refracting water.",
         "extended_pose_and_refraction"),
    25: ((259, 266, 466, 1050),
         "Overhead photograph of one adult swimmer in turquoise water, asymmetric crawl stroke with one arm forward, hips and legs visible beneath rippling water.",
         "asymmetric_crawl_and_leg_refraction"),
    47: ((212, 317, 615, 718),
         "Overhead pool photograph of one adult swimmer in an asymmetric stroke, one arm forward, torso and legs seen through clear water.",
         "asymmetric_pose_and_translucent_water"),
    50: ((47, 199, 661, 400),
         "Overhead pool photograph of one butterfly stroke swimmer, both arms spread, upper back at the surface, water splashing across the shoulders.",
         "butterfly_pose_and_water_crossing"),
    58: ((1515, 1371, 2410, 2222),
         "High overhead photograph of one person floating in dark open sea, asymmetric arms and legs visible through refracted surface water, pink swimwear.",
         "open_water_refraction_and_pose"),
}

# Keep these in the audit but not the actual training set: they cannot teach a
# complete, realistic swimmer. 6 and 55 are visibly clipped; 39 is artwork;
# 24 contains a watermark and fins; 18 is a near duplicate of 14.
ALL_PHOTO_EXCLUSIONS = {
    6: "clipped_body_and_no_reliable_person_detection",
    18: "near_duplicate_of_desktop_14",
    24: "visible_watermark_and_fins",
    34: "two_swimmers_in_one_frame",
    39: "illustration_not_photograph",
    51: "two_swimmers_in_one_frame",
    55: "body_clipped_by_frame_and_no_reliable_person_detection",
}
OPEN_WATER = {2, 4, 13, 20, 24, 25, 33, 35, 36, 41, 46, 55, 56, 58}
UNDERWATER_VIEW = {3, 52, 53, 54}
FLOATING = {11, 13, 14, 15, 28, 30, 31, 32, 33, 36, 37, 40, 41, 46, 48, 56, 57, 58}
TREADING = {2, 4, 19, 52}
SIDE_VIEW = {1, 4, 5, 6, 9, 10, 11, 15, 16, 19, 30, 38, 46, 49, 52}


def desktop_caption(index: int) -> str:
    domain = "open sea" if index in OPEN_WATER else "swimming pool"
    view = "side-view" if index in SIDE_VIEW else "overhead"
    action = "floating" if index in FLOATING else "treading water" if index in TREADING else "swimming"
    if index in UNDERWATER_VIEW:
        return f"Photograph of one adult swimmer underwater in a {domain}, body and limbs distorted by refraction."
    return (f"{view.capitalize()} photograph of one adult {action} in a {domain}, "
            "body partly obscured by real water ripples and splashes.")


def padded_crop_box(box: tuple[int, int, int, int], width: int, height: int) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = box
    body_w, body_h = x1 - x0, y1 - y0
    crop_w = min(width, round(body_w * 1.55))
    crop_h = min(height, round(body_h * 1.55))
    # Keep an interaction-water margin and at least 64 px where possible.
    crop_w = min(width, max(crop_w, body_w + 128))
    crop_h = min(height, max(crop_h, body_h + 128))
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    left = max(0, min(width - crop_w, round(cx - crop_w / 2)))
    top = max(0, min(height - crop_h, round(cy - crop_h / 2)))
    return left, top, left + crop_w, top + crop_h


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--desktop-policy", choices=("curated", "all_photos"), default="curated")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    repo = args.repo.resolve()
    audit_root = repo / "dataset_audits"
    source_audit = json.loads((audit_root / "desktop_training_review_20261019" / "manifest.json").read_text())
    source_items = source_audit["items"]
    args.output.mkdir(parents=True)
    crops = args.output / "auxiliary_crops"
    crops.mkdir()
    items: list[dict] = []
    captions: dict[str, str] = {}
    provenance: list[dict] = []
    seen: set[str] = set()
    for audit_name in AUDITS:
        audit = audit_root / audit_name
        manifest = json.loads((audit / "manifest.json").read_text())
        decisions = json.loads((audit / "decisions.json").read_text())
        original_captions = json.loads((audit / "captions.json").read_text())
        for item in manifest["items"]:
            name = item["filename"]
            if not decisions.get(name) or not Path(item["path"]).is_file():
                continue
            if name in seen:
                raise ValueError(f"duplicate approved filename: {name}")
            seen.add(name)
            copied = {key: item[key] for key in
                      ("filename", "path", "width", "height", "person_width", "person_height")}
            copied["source_audit"] = audit_name
            copied["role"] = "core_real_drone"
            copied["split"] = "validation" if args.desktop_policy == "all_photos" and name.startswith("sds_") and int(name.rsplit("_", 1)[-1].split(".")[0]) // 100 == 164 else "train"
            items.append(copied)
            captions[name] = original_captions.get(name, item.get("caption", "Nadir drone photograph of one swimmer at the ocean surface."))
    core_count = len(items)
    candidates = sorted(AUXILIARY) if args.desktop_policy == "curated" else list(range(len(source_items)))
    detected_boxes = {}
    if args.desktop_policy == "all_photos":
        from ultralytics import YOLO
        model = YOLO(str(repo / "models/yolo11m-pose.pt"))
        detect_ids = [index for index in candidates if index not in AUXILIARY and index not in ALL_PHOTO_EXCLUSIONS]
        results = model.predict([source_items[index]["path"] for index in detect_ids],
                                imgsz=768, device="cpu", verbose=False, conf=0.08)
        for index, result in zip(detect_ids, results):
            if len(result.boxes):
                bbox = result.boxes[0].xyxy[0].tolist()
                detected_boxes[index] = tuple(round(v) for v in bbox)
    for index in candidates:
        if index in ALL_PHOTO_EXCLUSIONS and args.desktop_policy == "all_photos":
            source = source_items[index]
            items.append({
                "filename": f"desktop_aux_{index:02d}.jpg", "path": source["path"],
                "width": source["width"], "height": source["height"],
                "person_width": 1, "person_height": 1,
                "role": "excluded_desktop", "split": "train",
                "rejection_reason": ALL_PHOTO_EXCLUSIONS[index],
            })
            continue
        if index in AUXILIARY:
            box, caption, contribution = AUXILIARY[index]
        elif index in detected_boxes:
            box = detected_boxes[index]
            caption = desktop_caption(index)
            contribution = "auxiliary_pose_or_water_texture"
        else:
            source = source_items[index]
            items.append({
                "filename": f"desktop_aux_{index:02d}.jpg", "path": source["path"],
                "width": source["width"], "height": source["height"],
                "person_width": 1, "person_height": 1,
                "role": "excluded_desktop", "split": "train",
                "rejection_reason": "no_reliable_person_detection",
            })
            continue
        source = Path(source_items[index]["path"])
        expected_hash = source_items[index]["sha256"]
        if hashlib.sha256(source.read_bytes()).hexdigest() != expected_hash:
            raise ValueError(f"Desktop source changed since review: {source}")
        with Image.open(source) as opened:
            photo = ImageOps.exif_transpose(opened).convert("RGB")
        width, height = photo.size
        if not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height):
            raise ValueError(f"invalid person box for {source}")
        crop_box = padded_crop_box(box, width, height)
        crop = photo.crop(crop_box)
        filename = f"desktop_aux_{index:02d}.jpg"
        path = crops / filename
        crop.save(path, quality=96, subsampling=0)
        item = {
            "filename": filename, "path": str(path.resolve()),
            "width": crop.width, "height": crop.height,
            "person_width": box[2] - box[0], "person_height": box[3] - box[1],
            "role": "auxiliary_pose_or_refraction", "contribution": contribution,
            "split": "train", "source_domain": "open_water" if index in OPEN_WATER else "pool_or_other",
            "pose_label": "floating" if index in FLOATING else "treading" if index in TREADING else "swimming",
            "surface_label": "underwater_view" if index in UNDERWATER_VIEW else "surface_view",
            "source": str(source), "source_sha256": expected_hash,
            "source_person_box_xyxy": list(box), "crop_box_xyxy": list(crop_box),
            "limitations": "Not a verified example of drone-scale partial submersion; pool/domain cues are captioned honestly.",
        }
        items.append(item)
        captions[filename] = caption
        provenance.append(item)
    approved_desktop = len(provenance)
    (args.output / "manifest.json").write_text(json.dumps({
        "description": "Fresh SDXL-inpaint LoRA training snapshot; real drone core plus small pose/refraction auxiliary set",
        "core_count": core_count, "auxiliary_count": approved_desktop,
        "excluded_desktop_count": len(candidates) - approved_desktop,
        "core_to_auxiliary_ratio": round(core_count / approved_desktop, 2),
        "source_rights_note": "Desktop stock/editorial image licenses were not documented; verify before publication or external distribution.",
        "items": items,
    }, indent=2) + "\n")
    (args.output / "decisions.json").write_text(json.dumps({item["filename"]: item["role"] != "excluded_desktop" for item in items}, indent=2) + "\n")
    (args.output / "captions.json").write_text(json.dumps(captions, indent=2) + "\n")
    (args.output / "auxiliary_provenance.json").write_text(json.dumps(provenance, indent=2) + "\n")
    print(f"Built {len(items)} records: {core_count} approved drone + {approved_desktop} auxiliary; "
          f"{len(candidates) - approved_desktop} Desktop images documented but excluded", flush=True)


if __name__ == "__main__":
    main()
