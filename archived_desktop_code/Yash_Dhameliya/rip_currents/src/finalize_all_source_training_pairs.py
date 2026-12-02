"""Prepare audited all-source pairs without claiming a swimmer outside the mask."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    args = parser.parse_args()
    root = args.dataset
    manifest = json.loads((root / "manifest_audited.json").read_text())
    changed = []
    for item in manifest["items"]:
        if item.get("mask_review"):
            # These masks may cover a limb, unrelated water, or another subject.
            # Preserve the image for the requested all-source run, while avoiding
            # an unsupported person/pose training claim.
            item["caption"] = "Photograph of a water scene."
            item["pose"] = "unlabeled"
            item["training_note"] = "person detection falls mostly outside edit mask"
            changed.append(item["filename"])
    (root / "manifest_training_ready.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (root / "captions_training_ready.json").write_text(json.dumps(
        {item["filename"]: item["caption"] for item in manifest["items"]}, indent=2) + "\n")
    summary = {
        "pairs": len(manifest["items"]),
        "train": sum(item["split"] == "train" for item in manifest["items"]),
        "validation": sum(item["split"] == "validation" for item in manifest["items"]),
        "mask_warning_neutralized": changed,
        "pose_counts": dict(Counter(item["pose"] for item in manifest["items"])),
        "caption_counts": dict(Counter(item["caption"] for item in manifest["items"])),
    }
    (root / "training_ready_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({key: value for key, value in summary.items()
                      if key not in {"mask_warning_neutralized", "caption_counts"}}, indent=2))


if __name__ == "__main__":
    main()
