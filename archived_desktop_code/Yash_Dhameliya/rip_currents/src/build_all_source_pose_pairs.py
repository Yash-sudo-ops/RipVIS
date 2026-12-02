"""Build an additive, source-complete swimmer inpainting dataset.

This deliberately records uncertain poses as generic person-in-water captions.
The source images are never modified. Related SeaDronesSee frames stay in one
train/validation group, including records repeated across extraction folders.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps


ROOT = Path(__file__).resolve().parents[1]
SEA_ROOT = ROOT / "dataset_sources/seadronessee_v2"
DESKTOP = Path("/home/cvl_project_ss26_dumitriu/Desktop/training dataset/training dataset 1")
EXISTING = ROOT / "dataset_sources/desktop277_canvases_20261030_042257/manifest.json"
SIZE = 1024
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".avif", ".webp"}

# Stroke labels from the original-photo contact-sheet review. These labels are
# intentionally sparse; an uncertain stroke must not be invented for training.
DESKTOP_FRONT_CRAWL = {109, 111, 113, 114, 125, 143, 147, 160, 166, 171, 275}
DESKTOP_FLOAT = {4, 6, 7, 12, 18, 23, 36, 47, 55, 58, 76, 90, 91, 92, 97,
                 103, 126, 134, 138, 146, 174, 177, 186, 187, 217, 231, 253,
                 260, 263, 266, 270, 272, 273}


def read_photo(path: Path) -> np.ndarray:
    with Image.open(path) as photo:
        rgb = np.asarray(ImageOps.exif_transpose(photo).convert("RGB"))
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def fit_canvas(image: np.ndarray) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    height, width = image.shape[:2]
    scale = SIZE / max(height, width)
    new_width, new_height = round(width * scale), round(height * scale)
    resized = cv2.resize(image, (new_width, new_height),
                         interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    left, top = (SIZE - new_width) // 2, (SIZE - new_height) // 2
    canvas = cv2.copyMakeBorder(resized, top, SIZE - new_height - top,
                                left, SIZE - new_width - left,
                                cv2.BORDER_REPLICATE)
    return canvas, (left, top, new_width, new_height)


def broad_mask(bounds: tuple[int, int, int, int]) -> np.ndarray:
    left, top, width, height = bounds
    mask = np.zeros((SIZE, SIZE), np.uint8)
    center = (left + width // 2, top + height // 2)
    axes = (min(round(width * .43), SIZE // 2 - 12),
            min(round(height * .43), SIZE // 2 - 12))
    cv2.ellipse(mask, center, axes, 0, 0, 360, 255, -1)
    return mask


def frame_window(frame: np.ndarray, box: list[int]) -> np.ndarray:
    x, y, width, height = box
    fh, fw = frame.shape[:2]
    side = max(width, height, 64)
    side = min(round(side * 1.65), fh, fw)
    center_x, center_y = x + width / 2, y + height / 2
    left = max(0, min(fw - side, round(center_x - side / 2)))
    top = max(0, min(fh - side, round(center_y - side / 2)))
    return frame[top:top + side, left:left + side]


def sea_pose_caption(name: str, old_captions: dict[str, str]) -> tuple[str, str]:
    prior = old_captions.get(name, "").lower()
    if "freestyle" in prior or "crawl" in prior:
        return "front_crawl", "Overhead drone photo of one adult swimming front crawl at the water surface."
    if "back-floating" in prior or "back floating" in prior:
        return "surface_float", "Overhead drone photo of one adult floating on the back in water."
    if "treading" in prior:
        return "treading", "Overhead drone photo of one adult treading water."
    return "unlabeled", "Overhead drone photo of one adult person in water."


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    (args.output / "images").mkdir(parents=True)
    (args.output / "masks").mkdir()

    old = json.loads(EXISTING.read_text())["items"]
    old_desktop = {item["source_path"]: item for item in old if item["filename"].endswith("_v0.png")}
    old_captions = {}
    for audit in ("seadronessee_highres_pose_triage_20261007",
                  "seadronessee_submerged_sequences_pose_20261007",
                  "combined_seadronessee_desktop_allphotos_v1_20261019"):
        path = ROOT / "dataset_audits" / audit / "captions.json"
        if path.exists():
            old_captions.update(json.loads(path.read_text()))

    items, errors = [], []
    desktop_files = sorted(path for path in DESKTOP.iterdir()
                           if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS)
    for index, source in enumerate(desktop_files):
        prior = old_desktop.get(str(source))
        pose = ("front_crawl" if index in DESKTOP_FRONT_CRAWL else
                "surface_float" if index in DESKTOP_FLOAT else "unlabeled")
        action = {"front_crawl": "swimming front crawl",
                  "surface_float": "floating at the surface",
                  "unlabeled": "in water"}[pose]
        caption = f"Photo of one adult person {action}."
        if prior:
            image_path, mask_path = Path(prior["path"]), Path(prior["mask_path"])
            if not image_path.is_file() or not mask_path.is_file():
                errors.append({"source": str(source), "reason": "existing_pair_missing"})
                continue
            mask_basis = "existing_body_axis_broad_mask"
        else:
            try:
                canvas, bounds = fit_canvas(read_photo(source))
            except Exception as exc:
                errors.append({"source": str(source), "reason": f"unreadable:{exc}"})
                continue
            image_path = args.output / "images" / f"desktop_{index:03d}.jpg"
            mask_path = args.output / "masks" / f"desktop_{index:03d}.png"
            cv2.imwrite(str(image_path), canvas, [cv2.IMWRITE_JPEG_QUALITY, 90])
            cv2.imwrite(str(mask_path), broad_mask(bounds))
            mask_basis = "fallback_central_broad_mask_unverified"
        items.append({"filename": f"desktop_{index:03d}.png", "path": str(image_path.resolve()),
                      "mask_path": str(mask_path.resolve()), "source_path": str(source),
                      "group": f"desktop_{index:03d}", "role": "desktop_source",
                      "pose": pose, "caption": caption, "mask_basis": mask_basis,
                      "annotation_basis": "contact_sheet" if pose != "unlabeled" else "pose_unverified",
                      "person_width": 350, "person_height": 350})

    seen_sea = set()
    sea_records = []
    for folder in sorted(SEA_ROOT.iterdir()):
        if not folder.is_dir() or not (folder / "selection.json").exists():
            continue
        for row in json.loads((folder / "selection.json").read_text()):
            stem = f"{row['split']}_{row['shard']}_{row['frame_id']}"
            for kind in ("crops", "frames"):
                source = folder / kind / (f"sds_{stem}.jpg" if kind == "crops" else f"{stem}.jpg")
                if not source.is_file():
                    errors.append({"source": str(source), "reason": "missing"})
                    continue
                key = str(source.resolve())
                if key in seen_sea:
                    continue
                seen_sea.add(key)
                sea_records.append((source, row, kind, stem))

    for index, (source, row, kind, stem) in enumerate(sea_records):
        try:
            image = read_photo(source)
            if kind == "frames":
                image = frame_window(image, row["bbox"])
            canvas, bounds = fit_canvas(image)
        except Exception as exc:
            errors.append({"source": str(source), "reason": f"unreadable:{exc}"})
            continue
        image_path = args.output / "images" / f"sea_{index:04d}.jpg"
        mask_path = args.output / "masks" / f"sea_{index:04d}.png"
        cv2.imwrite(str(image_path), canvas, [cv2.IMWRITE_JPEG_QUALITY, 90])
        cv2.imwrite(str(mask_path), broad_mask(bounds))
        pose, caption = sea_pose_caption(f"sds_{stem}.jpg", old_captions)
        # Blocks of nearby frame IDs are one sequence; crop and full-frame
        # versions of the same swimmer always receive the same split.
        group = f"sea_{row['split']}_{row['shard']}_{int(row['frame_id']) // 100}"
        items.append({"filename": image_path.name, "path": str(image_path.resolve()),
                      "mask_path": str(mask_path.resolve()), "source_path": str(source),
                      "group": group, "role": "seadronessee_source", "pose": pose,
                      "caption": caption, "mask_basis": "broad_water_window",
                      "annotation_basis": "prior_caption_review" if pose != "unlabeled" else "pose_unverified",
                      "person_width": 350, "person_height": 350})
        if (index + 1) % 100 == 0:
            print(f"[pairs] {index + 1}/{len(sea_records)} SeaDronesSee files", flush=True)

    # Deterministic group split. Keep the dataset complete and auditable; the
    # held-out source groups are used only for validation.
    groups = sorted({item["group"] for item in items})
    val_groups = {group for group in groups
                  if int(hashlib.sha256(group.encode()).hexdigest()[:8], 16) % 10 == 0}
    for item in items:
        item["split"] = "validation" if item["group"] in val_groups else "train"
    if not any(item["split"] == "validation" for item in items):
        raise RuntimeError("empty validation split")
    manifest = {"items": items, "errors": errors,
                "source_policy": "all readable Desktop training-dataset-1 files and all extracted SeaDronesSee crop/frame files"}
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (args.output / "decisions.json").write_text(json.dumps({item["filename"]: True for item in items}, indent=2) + "\n")
    (args.output / "captions.json").write_text(json.dumps({item["filename"]: item["caption"] for item in items}, indent=2) + "\n")
    summary = {"items": len(items), "desktop": sum(i["role"] == "desktop_source" for i in items),
               "sea": sum(i["role"] == "seadronessee_source" for i in items),
               "train": sum(i["split"] == "train" for i in items),
               "validation": sum(i["split"] == "validation" for i in items),
               "poses": dict(Counter(i["pose"] for i in items)), "errors": len(errors)}
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(summary, flush=True)


if __name__ == "__main__":
    main()
