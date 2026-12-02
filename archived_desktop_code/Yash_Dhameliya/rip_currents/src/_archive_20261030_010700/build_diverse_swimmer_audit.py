"""Create a sharp, non-duplicated training audit from prior human approvals.

This is an offline data-curation step.  Pose wording is retained only as a
caption for LoRA training; it is never supplied as ControlNet/OpenPose input.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from curate_real_swimmers import source_group


DEFAULT_AUDITS = (
    Path("dataset_audits/seadronessee_highres_pose_triage_20261007"),
    Path("dataset_audits/seadronessee_submerged_sequences_pose_20261007"),
)


def pose_class(caption: str) -> str:
    text = caption.lower()
    if "back" in text or "face upward" in text:
        return "back_float"
    if "scull" in text or "arms spread" in text:
        return "sculling"
    if "recovery" in text:
        return "front_crawl_recovery"
    if "asymmetric" in text or "changing stroke" in text:
        return "asymmetric_crawl"
    if "both arms forward" in text or "streamlined" in text or "glide" in text:
        return "streamline"
    if "freestyle" in text:
        return "freestyle"
    return "surface_swim"


def load_approved(audit: Path, min_sharpness: float) -> list[dict]:
    manifest = json.loads((audit / "manifest.json").read_text())
    decisions = json.loads((audit / "decisions.json").read_text())
    captions = json.loads((audit / "captions.json").read_text())
    result = []
    for item in manifest["items"]:
        name = item["filename"]
        if not decisions.get(name, False) or float(item.get("sharpness", 0)) < min_sharpness:
            continue
        if not Path(item["path"]).is_file():
            continue
        record = dict(item)
        record["caption"] = captions[name]
        record["pose_class"] = pose_class(captions[name])
        result.append(record)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--min-sharpness", type=float, default=25.0)
    parser.add_argument("--max-per-sequence", type=int, default=2)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f"refusing to overwrite {args.output}")

    # Prefer the sharpest copy of an item that appears in both earlier audits.
    by_name: dict[str, dict] = {}
    for audit in DEFAULT_AUDITS:
        for item in load_approved(audit, args.min_sharpness):
            name = item["filename"]
            if name not in by_name or item["sharpness"] > by_name[name]["sharpness"]:
                by_name[name] = item

    grouped: dict[str, list[dict]] = {}
    for item in by_name.values():
        grouped.setdefault(source_group(item["filename"]), []).append(item)
    selected = []
    for group in sorted(grouped):
        # High sharpness first, then prefer a less common declared pose label.
        selected.extend(sorted(grouped[group], key=lambda x: -float(x["sharpness"]))[:args.max_per_sequence])
    selected.sort(key=lambda x: (x["pose_class"], x["filename"]))

    args.output.mkdir(parents=True)
    manifest = {"items": selected, "description": "sharp, real, approved partially submerged swimmers"}
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (args.output / "decisions.json").write_text(json.dumps(
        {item["filename"]: True for item in selected}, indent=2) + "\n")
    (args.output / "captions.json").write_text(json.dumps(
        {item["filename"]: item["caption"] for item in selected}, indent=2) + "\n")
    (args.output / "summary.json").write_text(json.dumps({
        "samples": len(selected),
        "source_groups": len(grouped),
        "pose_classes": Counter(item["pose_class"] for item in selected),
        "min_sharpness": args.min_sharpness,
        "max_per_sequence": args.max_per_sequence,
    }, indent=2, default=dict) + "\n")
    print(json.dumps(json.loads((args.output / "summary.json").read_text()), indent=2))


if __name__ == "__main__":
    main()
