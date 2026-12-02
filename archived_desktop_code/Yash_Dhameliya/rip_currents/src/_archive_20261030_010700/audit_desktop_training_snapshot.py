"""Record a conservative visual review of the Desktop training dataset.

This audit does not approve or copy any image into SDXL training.  The source
folder is a heterogeneous collection of pool, editorial, floating and ocean
photos; the numbered exceptions below were checked at full resolution.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps


# Indexes refer to the alphabetically sorted 59-image snapshot dated 2026-10-19.
# All unlisted frames are pool/editorial or otherwise not matching the target.
EXCEPTIONS = {
    2: "upright_treading_in_lagoon",
    4: "oblique_monochrome_head_only",
    13: "upright_treading_not_swimming",
    20: "body_clear_but_head_and_torso_below_water",
    24: "fins_and_visible_watermark",
    30: "fashion_float_not_swimming",
    33: "face_up_float_not_partial_submersion",
    35: "floating_with_arm_clipped",
    36: "fashion_float_body_clipped",
    39: "illustration_not_photograph",
    41: "floating_over_water_and_watermark",
    46: "oblique_closeup_not_drone_scale",
    49: "side_view_not_drone_scale",
    55: "swimmer_clipped_by_frame",
    58: "strong_refraction_but_head_not_clearly_above_water",
}
REVIEW_ONLY = {20, 58}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")
    files = sorted(path for path in args.source.iterdir()
                   if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"})
    if len(files) != 59 or files[20].name != "1100848702706211822.jpg" or not files[58].name.startswith("wide-shot-person"):
        raise ValueError("source changed since visual review; review again before writing this audit")

    args.output.mkdir(parents=True)
    items = []
    for index, path in enumerate(files):
        with Image.open(path) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGB")
            width, height = image.size
            thumb = image.copy()
        reason = EXCEPTIONS.get(index, "pool_or_non_target_view")
        if index == 18:
            reason = "near_duplicate_pool_photo"
        status = "review_only" if index in REVIEW_ONLY else "reject"
        items.append({
            "filename": path.name,
            "path": str(path.resolve()),
            "index": index,
            "width": width,
            "height": height,
            "group": f"desktop_still_{index:02d}",
            "status": status,
            "reason": reason,
            "approved": False,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
        # One thumbnail per item; no source pixel or metadata is modified.
        thumb.thumbnail((230, 145))
        items[-1]["_thumb"] = thumb

    for page in range(2):
        sheet = Image.new("RGB", (1200, 1020), "#eeeeee")
        draw = ImageDraw.Draw(sheet)
        for j, item in enumerate(items[page * 30:(page + 1) * 30]):
            thumb = item.pop("_thumb")
            x = (j % 5) * 240 + (240 - thumb.width) // 2
            y = (j // 5) * 170
            sheet.paste(thumb, (x, y))
            draw.text(((j % 5) * 240 + 4, y + 147),
                      f"{item['index']:02d} {item['filename'][:18]}", fill="black")
        sheet.save(args.output / f"contact_sheet_{page}.jpg", quality=90)

    (args.output / "manifest.json").write_text(json.dumps({
        "description": "Desktop training-folder suitability review; no images approved for core swimmer training",
        "source": str(args.source.resolve()),
        "criteria": "nadir open-water swimmer, full anatomy, no jacket, sharp; head/upper torso above and hips/legs below crossing water",
        "items": items,
    }, indent=2) + "\n")
    (args.output / "decisions.json").write_text(json.dumps(
        {item["filename"]: False for item in items}, indent=2) + "\n")
    (args.output / "summary.json").write_text(json.dumps({
        "total": len(items),
        "approved_for_core_training": 0,
        "review_only": [items[index]["filename"] for index in sorted(REVIEW_ONLY)],
        "status_counts": dict(Counter(item["status"] for item in items)),
        "reason_counts": dict(Counter(item["reason"] for item in items)),
        "longest_side_below_1024": sum(max(item["width"], item["height"]) < 1024 for item in items),
        "shortest_side_below_512": sum(min(item["width"], item["height"]) < 512 for item in items),
        "exact_duplicate_files": len(items) - len({item["sha256"] for item in items}),
        "source_rights_documented_in_folder": False,
    }, indent=2) + "\n")
    print(args.output / "summary.json")


if __name__ == "__main__":
    main()
