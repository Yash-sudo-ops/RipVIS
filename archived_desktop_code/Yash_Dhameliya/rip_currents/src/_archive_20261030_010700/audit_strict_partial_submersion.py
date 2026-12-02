"""Conservative, non-destructive audit of existing real swimmer images.

This is a visual-selection record, not an automated submersion detector.  The
source contact sheets were reviewed and the listed near misses opened at native
resolution.  An old `candidate` triage label never implies training approval.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps


ROOT = Path(__file__).resolve().parents[1]
AUDITS = ROOT / "dataset_audits"
OUTPUT = AUDITS / "strict_partial_submersion_20261022"
SOURCES = {
    "seadronessee_selective": AUDITS / "seadronessee_highres_pose_triage_20261007" / "manifest.json",
    "seadronessee_sequences": AUDITS / "seadronessee_submerged_sequences_pose_20261007" / "manifest.json",
    "seadronessee_single": AUDITS / "seadronessee_single_highres_review_20261008" / "manifest.json",
    "desktop": AUDITS / "desktop_training_review_20261019" / "manifest.json",
}

# Useful examples of a *single* property, but none verifies the complete target
# (sharp complete anatomy, prone swimming, upper body above, hips/legs below,
# crossing waves, and a suitable overhead camera angle).
NEAR_MISSES = {
    "sds_train_000_10195.jpg": "visible_water_contact_but_treading_and_soft_anatomy",
    "sds_train_001_5356.jpg": "complete_pose_but_weak_surface_occlusion",
    "sds_train_001_4789.jpg": "strong_wake_but_life_jacket_and_obscured_anatomy",
    "sds_train_002_5444.jpg": "swimming_pose_but_small_soft_and_upper_body_obscured",
    "sds_val_000_10430.jpg": "water_interaction_but_small_soft_wetsuit_anatomy",
    "sds_val_000_3487.jpg": "visible_submerged_lower_body_but_oblique_treading_pose",
    "1100848702706211822.jpg": "sharp_overhead_anatomy_but_head_underwater",
    "wide-shot-person-wearing-pink-white-swimsuit-swimming-clear-sea.jpg":
        "sharp_refraction_but_head_and_torso_underwater",
}


def main() -> None:
    if OUTPUT.exists():
        raise FileExistsError(f"refusing to overwrite {OUTPUT}")
    rows = []
    for source, manifest_path in SOURCES.items():
        data = json.loads(manifest_path.read_text())
        for original in data["items"]:
            path = Path(original["path"])
            name = original["filename"]
            near_miss = NEAR_MISSES.get(name)
            exists = path.is_file()
            rows.append({
                "source": source,
                "filename": name,
                "path": str(path),
                "source_group": original.get("group"),
                "width": original["width"],
                "height": original["height"],
                "prior_automatic_triage": original.get("triage"),
                "source_exists": exists,
                "status": "missing_source" if not exists else "reference_only" if near_miss else "not_approved",
                "reason": "source_file_missing" if not exists else near_miss or "contact_sheet_did_not_verify_all_strict_criteria",
                "approved_for_training": False,
            })

    # Some SeaDronesSee frames were cropped into more than one candidate pool.
    counts = Counter(row["status"] for row in rows)
    unique_images = len({row["filename"] for row in rows})
    OUTPUT.mkdir(parents=True)
    sheet_items = []
    seen = set()
    for row in rows:
        if row["status"] == "reference_only" and row["filename"] not in seen:
            seen.add(row["filename"])
            sheet_items.append(row)
    sheet = Image.new("RGB", (1200, 720), "#f4f4f4")
    draw = ImageDraw.Draw(sheet)
    for index, row in enumerate(sheet_items):
        with Image.open(row["path"]) as opened:
            preview = ImageOps.exif_transpose(opened).convert("RGB")
        preview.thumbnail((570, 145))
        x = (index % 2) * 600 + (600 - preview.width) // 2
        y = (index // 2) * 180
        sheet.paste(preview, (x, y))
        draw.text(((index % 2) * 600 + 8, y + 148),
                  f"{index + 1}. {row['filename'][:55]}", fill="black")
    sheet.save(OUTPUT / "near_misses_contact_sheet.jpg", quality=92)

    summary = {
        "source_entries_reviewed_via_contact_sheets_and_prior_manifests": len(rows),
        "unique_filenames": unique_images,
        "approved_strict_training_examples": 0,
        "reference_only_unique_images": len(sheet_items),
        "status_counts_including_duplicate_crops": dict(counts),
        "missing_source_files": sum(not row["source_exists"] for row in rows),
        "limitations": [
            "Contact-sheet screening plus native-resolution spot checks; not every frame was individually zoomed.",
            "Reference-only images must not silently enter the core training set.",
            "Desktop image licensing/provenance is not verified for model training.",
        ],
    }
    (OUTPUT / "manifest.json").write_text(json.dumps({
        "criteria": "one sharp, complete prone swimmer; head/upper torso above surface; water visibly crossing body; hips and both legs visibly submerged; overhead drone view; no clipping or near-duplicate",
        "method": "Conservative visual screen of existing contact sheets; native-size inspection of near misses; no automatic approval",
        "sources": {name: str(path) for name, path in SOURCES.items()},
        "items": rows,
    }, indent=2) + "\n")
    (OUTPUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
