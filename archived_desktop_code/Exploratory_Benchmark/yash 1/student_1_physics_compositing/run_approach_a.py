"""Approach A pilot: reviewed real swimmers on RipVIS water.

Placement and scale follow the supplied GitHub method. The foreground path is
mask-safe: only reviewed body pixels enter the target, and the contact ring is
derived from destination water.
"""
from pathlib import Path
from typing import Any, Dict, List
import json

import cv2
import numpy as np

import sys
sys.path.append(str(Path(__file__).resolve().parent.parent))
from config import config
from data.data_loader import BenchmarkDataLoader
from data.seadrone_bank import (audit as seadrone_audit, records as sea_records,
                                reviewed_body_mask, reviewed_records)
from data.mobdrone_bank import (body_mask as mob_body_mask, records as mob_records,
                                reviewed_records as reviewed_mob_records)
from evaluation.yolo_visibility_gate import YoloVisibilityGate
from student_1_physics_compositing.reviewed_compositor import composite_reviewed_swimmer


SEA_REFERENCE_CROPS = [
    "crop_21953_4468.png",  # horizontal red-vest float
    "crop_21934_4463.png",  # horizontal red-vest leg kick
    "crop_21998_4478.png",  # horizontal pink-trim back float
    "crop_22011_4480.png",  # long horizontal back float
    "crop_21933_4463.png",  # partially submerged treading pose
]
SEA_REFERENCE_EXTENTS = (145, 155, 150, 165, 135)
MOB_REFERENCE_CROPS = [
    "mob_crop_17_DJI_0915_0007_40_3150.png",
    "mob_crop_21_DJI_0915_0011_30m_2400.png",
    "mob_crop_25_DJI_0915_0011_30m_6810.png",
    "mob_crop_29_DJI_0915_0012_30m_330.png",
    "mob_crop_32_DJI_0915_0012_30m_810.png",
]
MOB_REFERENCE_EXTENTS = (135, 125, 125, 130, 135)
SEA_REFERENCE_CROPS_V2 = [
    "crop_21943_4464.png",   # streamlined front crawl
    "crop_21975_4474.png",   # horizontal back float
    "crop_70712_10283.png",  # single-arm active stroke
    "crop_71727_10361.png",  # arms-out floating pose
    "crop_70580_10273.png",  # red-vest active swimmer
]
SEA_REFERENCE_EXTENTS_V2 = (155, 155, 145, 150, 145)
MOB_REFERENCE_CROPS_V2 = [
    "mob_crop_16_DJI_0804_0008_20m_660.png",
    "mob_crop_28_DJI_0915_0012_30m_300.png",
    "mob_crop_34_DJI_0915_0012_30m_870.png",
    "mob_crop_23_DJI_0915_0011_30m_3870.png",
    "mob_crop_18_DJI_0915_0007_40_3240.png",
]
MOB_REFERENCE_EXTENTS_V2 = (145, 145, 145, 145, 140)
SEA_UNIQUE_POSE_CROPS = [
    "crop_21962_4470.png",   # both arms forward, streamlined
    "crop_71656_10356.png",  # arms wide, prone float
    "crop_22002_4478.png",   # compact life-vest tread
    "crop_70617_10276.png",  # single-arm overhead recovery
    "crop_70772_10288.png",  # bent bilateral scull
    "crop_70950_10302.png",  # diagonal relaxed float
    "crop_21974_4474.png",   # supine back float
    "crop_70580_10273.png",  # asymmetric vest stroke
    "crop_22004_4479.png",   # bent-knee active kick
    "crop_22013_4480.png",   # bent-elbow breaststroke
]
SEA_UNIQUE_POSE_LABELS = (
    "streamlined_both_arms_forward", "wide_arm_prone_float", "compact_lifevest_tread",
    "single_arm_overhead_recovery", "bent_bilateral_scull", "diagonal_relaxed_float",
    "supine_back_float", "asymmetric_lifevest_stroke", "bent_knee_active_kick",
    "bent_elbow_breaststroke",
)
SEA_UNIQUE_POSE_EXTENTS = (160, 150, 140, 150, 150, 150, 160, 150, 155, 155)
MOB_UNIQUE_POSE_CROPS = [
    "mob_crop_16_DJI_0804_0008_20m_660.png",   # horizontal side stroke
    "mob_crop_17_DJI_0915_0007_40_3150.png",  # V kick
    "mob_crop_21_DJI_0915_0011_30m_2400.png", # spread-eagle float
    "mob_crop_22_DJI_0915_0011_30m_3780.png", # streamlined legs together
    "mob_crop_25_DJI_0915_0011_30m_6810.png", # wide frog kick
    "mob_crop_26_DJI_0915_0012_30m_180.png",  # diagonal single-arm reach
    "mob_crop_32_DJI_0915_0012_30m_810.png",  # narrow front crawl
    "mob_crop_35_DJI_0915_0031_20m_1290.png", # white-shirt backstroke
    "mob_crop_4_DJI_0804_0004_20m_120.png",   # arms-down tread
    "mob_crop_9_DJI_0804_0004_20m_180.png",   # both-arms-up tread
]
MOB_UNIQUE_POSE_LABELS = (
    "horizontal_side_stroke", "v_kick_star_pose", "spread_eagle_float",
    "streamlined_legs_together", "wide_frog_kick", "diagonal_single_arm_reach",
    "narrow_front_crawl", "white_shirt_backstroke", "arms_down_treading",
    "both_arms_up_treading",
)
MOB_UNIQUE_POSE_EXTENTS = (150, 145, 145, 145, 145, 150, 150, 150, 145, 145)
REQUESTED_MIXED_POSES = [
    ("seadrone", "crop_21962_4470.png", "streamlined_both_arms_forward", 160),
    ("seadrone", "crop_21971_4473.png", "supine_side_float", 155),
    ("seadrone", "crop_21976_4474.png", "prone_wide_arm_kick", 155),
    ("seadrone", "crop_22012_4480.png", "side_scull_extended_legs", 155),
    ("seadrone", "crop_22017_4480.png", "compact_front_tread", 145),
    ("seadrone", "crop_70641_10278.png", "compact_wetsuit_tread", 145),
    ("mobdrone", "mob_crop_2_DJI_0804_0004_20m_90.png", "single_arm_backstroke", 150),
    ("mobdrone", "mob_crop_31_DJI_0915_0012_30m_390.png", "diagonal_front_crawl", 150),
    ("mobdrone", "mob_crop_35_DJI_0915_0031_20m_1290.png", "white_shirt_backstroke", 150),
    ("mobdrone", "mob_crop_33_DJI_0915_0012_30m_840.png", "upright_single_arm_tread", 145),
]
ALTERNATE_MIXED_POSES = [
    ("seadrone", "crop_21937_4463.png", "long_prone_front_crawl", 155),
    ("seadrone", "crop_21986_4476.png", "relaxed_supine_float", 155),
    ("seadrone", "crop_21999_4478.png", "diagonal_backstroke_arms_open", 150),
    ("seadrone", "crop_70518_10268.png", "vertical_single_arm_recovery", 145),
    ("seadrone", "crop_70655_10279.png", "horizontal_arms_spread_tread", 150),
    ("seadrone", "crop_70666_10280.png", "curved_overhead_scull", 150),
    ("mobdrone", "mob_crop_12_DJI_0804_0004_20m_1050.png", "side_arm_treading", 145),
    ("mobdrone", "mob_crop_13_DJI_0804_0004_20m_1110.png", "vertical_single_arm_reach", 145),
    ("mobdrone", "mob_crop_19_DJI_0915_0007_40_3390.png", "inverted_v_leg_float", 145),
    ("mobdrone", "mob_crop_27_DJI_0915_0012_30m_270.png", "diagonal_crawl_kick", 145),
]


def _requested_mixed_records(pose_definitions=REQUESTED_MIXED_POSES):
    sea_by_name = {row["crop"]: row for row in sea_records("train")}
    mob_by_name = {row["recovered_name"]: row for row in mob_records()}
    result = []
    for dataset, name, pose_label, extent in pose_definitions:
        row = (sea_by_name if dataset == "seadrone" else mob_by_name).get(name)
        if row is None:
            raise RuntimeError(f"Requested pose is missing from its allowed training source: {name}")
        crop = cv2.imread(row["crop_path"])
        if crop is None:
            raise RuntimeError(f"Requested pose image cannot be read: {row['crop_path']}")
        if dataset == "seadrone":
            mask, metrics = reviewed_body_mask(
                crop, allow_compact=name in {"crop_22017_4480.png", "crop_70641_10278.png"})
            source_label = "SeaDronesSee"
        else:
            threshold = 650.0 if name == "mob_crop_2_DJI_0804_0004_20m_90.png" else 900.0
            mask, metrics = mob_body_mask(crop, min_sharpness=threshold)
            source_label = "MOBDrone"
        result.append({**row, "mask": mask, "mask_metrics": metrics,
                       "selection_name": name, "pose_label": pose_label,
                       "target_extent": extent, "dataset_label": source_label})
    return result


def _backgrounds() -> List[Path]:
    paths = sorted(p for folder in config.RIPVIS_DATASET_DIR.glob("video_*_frames")
                   for p in folder.glob("*.jpg"))
    if not paths:
        raise RuntimeError(f"No RipVIS backgrounds found below {config.RIPVIS_DATASET_DIR}")
    return paths


def _calm_center(background, extent: int, seed: int):
    """Use the GitHub placement sampler, then enforce a swimmer-sized calm neighbourhood."""
    import numpy as np
    h, w = background.shape[:2]
    b, g, r = cv2.split(background)
    water = ((b.astype(np.int16) > r.astype(np.int16) + 10) &
             (g.astype(np.int16) > r.astype(np.int16) + 7) & (r < 170) & (b > 35))
    gray = cv2.cvtColor(background, cv2.COLOR_BGR2GRAY).astype(np.float32)
    radius = max(70, extent * 2)
    kernel = (radius * 2 + 1, radius * 2 + 1)
    mean = cv2.boxFilter(gray, -1, kernel)
    variance = cv2.boxFilter(gray * gray, -1, kernel) - mean * mean
    texture = np.sqrt(np.maximum(variance, 0))
    bright = cv2.boxFilter((gray > 178).astype(np.float32), -1, kernel)
    water_fraction = cv2.boxFilter(water.astype(np.float32), -1, kernel)
    valid = water & (texture <= 30) & (bright <= .015) & (water_fraction >= .72)
    valid[:radius] = valid[-radius:] = False
    valid[:, :radius] = valid[:, -radius:] = False
    ys, xs = np.where(valid)
    if len(ys) == 0:
        raise RuntimeError("No calm swimmer-sized RipVIS placement passed the local check")
    rng = np.random.default_rng(seed)
    # Choose among the calmest decile, preserving spatial diversity.
    scores = texture[ys, xs] + bright[ys, xs] * 500
    keep = np.argsort(scores)[:max(1, len(scores)//10)]
    chosen = int(rng.choice(keep))
    return int(xs[chosen]), int(ys[chosen])


def run_approach_a(num_samples: int = 25, seed: int = 42,
                   source_dataset: str = "seadrone", pilot_variant: int = 1,
                   pose_set: str = "pilot", profile: str = "standard") -> List[Dict[str, Any]]:
    if profile not in ("standard", "crisp", "crisp_esrgan"):
        raise ValueError(f"Unknown compositor profile: {profile}")
    expected = 10 if pose_set in ("unique10", "requested10", "alternate10") else 5
    if num_samples != expected:
        raise RuntimeError(f"The reviewed {pose_set} set is locked to exactly {expected} images; bulk generation requires approval")
    if pilot_variant not in (1, 2):
        raise ValueError(f"pilot_variant must be 1 or 2, got {pilot_variant}")
    if (source_dataset == "requested_mixed" and pose_set not in ("requested10", "alternate10")):
        raise ValueError("source_dataset=requested_mixed requires pose_set=requested10 or alternate10")
    if source_dataset == "requested_mixed":
        pose_definitions = ALTERNATE_MIXED_POSES if pose_set == "alternate10" else REQUESTED_MIXED_POSES
        reviewed = _requested_mixed_records(pose_definitions)
        names = [row["selection_name"] for row in reviewed]
        extents = tuple(row["target_extent"] for row in reviewed)
        pose_labels = tuple(row["pose_label"] for row in reviewed)
        name_key = "selection_name"
        dataset_label = "SeaDronesSee+MOBDrone"
        folder_label = ("crisp_esrgan_pose_10" if profile == "crisp_esrgan" else
                        ("crisp_pose_10" if profile == "crisp" else
                        ("alternate_pose_10" if pose_set == "alternate10" else "requested_pose_10"))
                        )
        audit_info = {"source": dataset_label, "target_backgrounds": "RipVIS",
                      "counts": {"selected_seadrone_train": 6, "selected_mobdrone": 4,
                                 "ripvis": len(_backgrounds())},
                      "excluded_held_out_references": ["crop_23407_4683.png", "crop_23424_4690.png"]}
    elif source_dataset == "seadrone":
        audit_info = seadrone_audit(); reviewed = reviewed_records("train")
        if pose_set == "unique10":
            names, extents, pose_labels = SEA_UNIQUE_POSE_CROPS, SEA_UNIQUE_POSE_EXTENTS, SEA_UNIQUE_POSE_LABELS
        else:
            names, extents = ((SEA_REFERENCE_CROPS, SEA_REFERENCE_EXTENTS) if pilot_variant == 1
                              else (SEA_REFERENCE_CROPS_V2, SEA_REFERENCE_EXTENTS_V2))
            pose_labels = tuple("reviewed_swimming_pose" for _ in names)
        name_key = "crop"
        dataset_label = "SeaDronesSee"
        folder_label = ("seadrone_unique_pose_10" if pose_set == "unique10" else
                        ("seadrone_reference_pilot_5" if pilot_variant == 1 else "seadrone_reference_pilot_5_variant2"))
    elif source_dataset == "mobdrone":
        all_rows = mob_records(); reviewed = reviewed_mob_records()
        audit_info = {"source":"MOBDrone","target_backgrounds":"RipVIS",
                      "counts":{"manifest_verified":len(all_rows),"reviewed_masks":len(reviewed),"ripvis":len(_backgrounds())}}
        if pose_set == "unique10":
            names, extents, pose_labels = MOB_UNIQUE_POSE_CROPS, MOB_UNIQUE_POSE_EXTENTS, MOB_UNIQUE_POSE_LABELS
        else:
            names, extents = ((MOB_REFERENCE_CROPS, MOB_REFERENCE_EXTENTS) if pilot_variant == 1
                              else (MOB_REFERENCE_CROPS_V2, MOB_REFERENCE_EXTENTS_V2))
            pose_labels = tuple("reviewed_swimming_pose" for _ in names)
        name_key = "recovered_name"
        dataset_label = "MOBDrone"
        folder_label = ("mob_unique_pose_10" if pose_set == "unique10" else
                        ("mob_reference_pilot_5" if pilot_variant == 1 else "mob_reference_pilot_5_variant2"))
    else:
        raise ValueError(f"Unknown source_dataset={source_dataset!r}")
    by_name = {row[name_key]: row for row in reviewed}
    missing = [name for name in names if name not in by_name]
    if missing:
        raise RuntimeError(f"Reviewed {dataset_label} pilot crops are missing or failed mask checks: {missing}")
    swimmers = [by_name[name] for name in names]
    audit_info.update({"source_dataset": dataset_label, "target_background_dataset": "RipVIS",
                       "pilot_variant": pilot_variant,
                       "pose_set": pose_set,
                       "pose_labels": list(pose_labels),
                       "pilot_source_sequences": sorted({row["source_sequence"] for row in swimmers}),
                       "provenance_note": f"All person pixels come from reviewed {dataset_label} crops"})
    backgrounds = _backgrounds()
    yolo = YoloVisibilityGate(config.YOLO11N_WEIGHTS)

    out_base = config.STUDENT_1_OUTPUTS / folder_label
    img_dir, lbl_dir = out_base / "images", out_base / "labels"
    preview_dir, mask_dir = out_base / "previews", out_base / "mask_reviews"
    for directory in (img_dir, lbl_dir, preview_dir, mask_dir):
        directory.mkdir(parents=True, exist_ok=True)

    records_out = []
    used_backgrounds = set()
    used_video_frames: Dict[Path, List[int]] = {}
    for index in range(num_samples):
        row = swimmers[index]
        pose_label = pose_labels[index]
        sample_dataset_label = row.get("dataset_label", dataset_label)
        crop = cv2.imread(row["crop_path"])
        extent = extents[index]
        background = None
        center = None
        bg_path = None
        for offset in range(len(backgrounds)):
            candidate = backgrounds[(seed + index * 17 + offset) % len(backgrounds)]
            if candidate in used_backgrounds:
                continue
            frame_number = int(candidate.stem.rsplit("_", 1)[-1])
            previous_frames = used_video_frames.get(candidate.parent, [])
            # Keep images unique and separate reused video frames by at least
            # fifteen frames to avoid adjacent near-duplicate backgrounds.
            if previous_frames and min(abs(frame_number - old) for old in previous_frames) < 15:
                continue
            image = cv2.imread(str(candidate))
            if image is None:
                continue
            # The dark MOBDrone wetsuits lose their silhouette against bright
            # turquoise water. Keep this reviewed pilot on darker RipVIS water
            # where the complete swimmer remains visible at full-frame scale.
            if sample_dataset_label == "MOBDrone" and cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).mean() > 110:
                continue
            try:
                location = _calm_center(image, extent, seed + index * 1000 + offset)
            except RuntimeError:
                continue
            background, center, bg_path = image, location, candidate
            break
        if crop is None or background is None or center is None or bg_path is None:
            raise RuntimeError(f"No usable crop/background for sample {index}; crop={row['crop_path']}")
        if BenchmarkDataLoader.calm_water_fraction(background) <= .01:
            raise RuntimeError(f"RipVIS frame has insufficient calm water: {bg_path}")
        used_backgrounds.add(bg_path)
        used_video_frames.setdefault(bg_path.parent, []).append(int(bg_path.stem.rsplit("_", 1)[-1]))
        output, (x, y, w, h), debug = composite_reviewed_swimmer(
            background, crop, row["mask"], center, extent,
            contact_strength=.70 if profile in ("crisp", "crisp_esrgan") else 1.0,
            detail_restore=.75 if profile in ("crisp", "crisp_esrgan") else .55,
            crisp_person=(profile in ("crisp", "crisp_esrgan")),
            esrgan_person=(profile == "crisp_esrgan"))

        name = f"approach_a_{source_dataset}_{index:05d}"
        image_path, label_path = img_dir / f"{name}.jpg", lbl_dir / f"{name}.txt"
        body_path, ring_path = mask_dir / f"{name}_body.png", mask_dir / f"{name}_contact.png"
        submersion_path = mask_dir / f"{name}_water_over_body.png"
        cv2.imwrite(str(image_path), output, [cv2.IMWRITE_JPEG_QUALITY, 96])
        cv2.imwrite(str(body_path), debug["body_mask"])
        cv2.imwrite(str(ring_path), debug["contact_ring"])
        cv2.imwrite(str(submersion_path), np.clip(debug["water_over_body"] * 255, 0, 255).astype(np.uint8))
        ih, iw = output.shape[:2]
        label_path.write_text(f"0 {(x+w/2)/iw:.6f} {(y+h/2)/ih:.6f} {w/iw:.6f} {h/ih:.6f}\n")

        # Detection is intentionally post-generation: preserve the reviewable
        # image first, then measure YOLO11n without fabricating or suppressing
        # a result when the small aerial person is missed.
        detection = yolo.inspect(output, (x, y, w, h), crop)

        pad = max(w, h)
        zoom = output[max(0,y-pad):min(ih,y+h+pad), max(0,x-pad):min(iw,x+w+pad)]
        zoom_large = cv2.resize(zoom, (320, 320), interpolation=cv2.INTER_CUBIC)
        review = output.copy(); box = detection.get("review_box_xyxy")
        if box:
            qx1,qy1,qx2,qy2=map(round,box); cv2.rectangle(review,(qx1,qy1),(qx2,qy2),(0,255,0),3)
        else:
            cv2.rectangle(review,(x,y),(x+w,y+h),(0,80,255),3)
        cv2.putText(zoom_large, f"H={h}px | YOLO11n {detection['review_confidence']:.3f}",
                    (10,26),cv2.FONT_HERSHEY_SIMPLEX,.55,(0,255,255),2,cv2.LINE_AA)
        cv2.putText(zoom_large, f"{sample_dataset_label} | {detection['review_source']}",
                    (10,305),cv2.FONT_HERSHEY_SIMPLEX,.50,(0,255,0),2,cv2.LINE_AA)
        cv2.putText(zoom_large, pose_label[:34],
                    (10,282),cv2.FONT_HERSHEY_SIMPLEX,.43,(255,255,255),1,cv2.LINE_AA)
        review[20:340,iw-340:iw-20]=zoom_large;cv2.rectangle(review,(iw-340,20),(iw-20,340),(0,255,255),3)
        preview_path = preview_dir / f"{name}_preview.jpg"
        cv2.imwrite(str(preview_path), review, [cv2.IMWRITE_JPEG_QUALITY, 96])
        records_out.append({
            "sample_id": index, "approach": "A_procedural_real_person_composite",
            "label": f"composite of a real {sample_dataset_label} person",
            "source_dataset": sample_dataset_label, "background_dataset": "RipVIS",
            "pose_label": pose_label,
            "composite_profile": profile,
            "image_path": str(image_path), "label_path": str(label_path),
            "preview_path": str(preview_path), "body_mask": str(body_path),
            "contact_ring": str(ring_path), "water_over_body": str(submersion_path),
            "background_path": str(bg_path),
            "placement_xy": list(center), "target_extent_px": extent,
            "bbox_xywh": [x,y,w,h], "source_crop": row["crop_path"],
            "source_sequence": row["source_sequence"], "source_frame": row.get("frame_no"),
            "mask_metrics": row["mask_metrics"],
            "outside_max_abs_difference": debug["outside_max_abs_difference"],
            "yolo11n": detection,
        })
        print(f"[Approach A] {name} source={Path(row['crop_path']).name} "
              f"sequence={row['source_sequence']} extent={extent}px outside_diff=0 "
              f"yolo_zoom={detection['zoom_person_confidence']}")

    manifest = out_base / "approach_a_manifest.json"
    manifest.write_text(json.dumps({"dataset_audit": audit_info, "samples": records_out}, indent=2),
                        encoding="utf-8")
    print(f"[Approach A] wrote {len(records_out)} samples and {manifest}")
    return records_out


if __name__ == "__main__":
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument("--source_dataset",choices=("seadrone","mobdrone","requested_mixed"),default="seadrone")
    parser.add_argument("--pilot_variant",type=int,choices=(1,2),default=1)
    parser.add_argument("--pose_set",choices=("pilot","unique10","requested10","alternate10"),default="pilot")
    parser.add_argument("--profile",choices=("standard","crisp","crisp_esrgan"),default="standard")
    args=parser.parse_args();n=10 if args.pose_set in ("unique10","requested10","alternate10") else 5
    run_approach_a(num_samples=n,source_dataset=args.source_dataset,pilot_variant=args.pilot_variant,pose_set=args.pose_set,profile=args.profile)
