"""Build a reviewable real-swimmer dataset from the local MOBDrone crops.

This command deliberately does not call an item "approved" automatically.  The
source manifest labels every crop as ``active_swim`` even when it contains an
upright person, a life jacket, a clipped body, or mostly glare.  We therefore:

1. compute only objective triage measurements;
2. write contact sheets for visual review; and
3. keep human approval in a separate ``decisions.json`` file.

The resulting manifest is suitable as the input to a real-image SDXL inpainting
dataset.  It contains paths to the original crops; it does not copy or alter
the source dataset.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import cv2
import numpy as np


DEFAULT_SOURCE = (Path.home() / "Desktop/Exploratory_Benchmark/RIP_CURRENT/data/"
                  "mobdrone_swimmers")


@dataclass(frozen=True)
class ReviewItem:
    filename: str
    path: str
    group: str
    width: int
    height: int
    person_width: int
    person_height: int
    altitude_m: float
    pitch_deg: float
    sharpness: float
    vivid_centre_fraction: float
    pose_confidence: float
    visible_joints: int
    visible_distal_joints: int
    pose_elongation: float
    triage: str
    reasons: tuple[str, ...]
    approved: bool


def source_group(filename: str) -> str:
    """A conservative video/sequence key used for leak-free splitting."""
    stem = Path(filename).stem
    if stem.startswith("mob_crop_"):
        parts = stem.split("_")
        return "_".join(parts[3:-1]) if len(parts) > 5 else stem
    match = re.fullmatch(r"crop_\d+_(\d+)", stem)
    if match:
        # Consecutive SeaDronesSee frame ids come from the same short sequence.
        return f"sds_sequence_{int(match.group(1)) // 100}"
    match = re.fullmatch(r"sds_(train|val)_\d+_(\d+)", stem)
    if match:
        # The selective harvester keeps one frame per short interval.  A wider
        # hundred-frame group prevents adjacent views of the same swimmer from
        # leaking between training and validation.  Deliberately omit the
        # source split: SeaDronesSee train/val exports can contain adjacent
        # frame-number runs of the same scene.
        return f"sds_sequence_{int(match.group(2)) // 100}"
    return stem


def measurements(image: np.ndarray) -> tuple[float, float]:
    """Return sharpness and warm vivid colour fraction near the crop centre."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    vivid = (s > 90) & (v > 90) & ((h <= 48) | (h >= 150))
    height, width = vivid.shape
    centre = np.zeros_like(vivid, dtype=np.uint8)
    cv2.ellipse(centre, (width // 2, height // 2),
                (max(1, round(width * 0.35)), max(1, round(height * 0.35))),
                0, 0, 360, 1, -1)
    vivid_fraction = float(np.count_nonzero(vivid & (centre > 0)) /
                           max(1, np.count_nonzero(centre)))
    return sharpness, vivid_fraction


def triage_item(record: dict, source: Path, decisions: dict[str, bool]) -> ReviewItem | None:
    filename = str(record["filename"])
    path = source / filename
    image = cv2.imread(str(path))
    if image is None:
        return None
    height, width = image.shape[:2]
    sharpness, vivid = measurements(image)
    person_width = int(record.get("width", width))
    person_height = int(record.get("height", height))
    reasons: list[str] = []
    if min(person_width, person_height) < 45:
        reasons.append("person_too_small")
    if sharpness < 18:
        reasons.append("too_blurry")
    if vivid > 0.12:
        reasons.append("possible_life_jacket")
    if min(width, height) < 64:
        reasons.append("crop_too_small")

    hard_reject = {"person_too_small", "too_blurry", "crop_too_small"} & set(reasons)
    triage = "reject" if hard_reject else ("review" if reasons else "candidate")
    return ReviewItem(
        filename=filename,
        path=str(path),
        group=source_group(filename),
        width=width,
        height=height,
        person_width=person_width,
        person_height=person_height,
        altitude_m=float(record.get("alt_m", 0.0)),
        pitch_deg=float(record.get("pitch_deg", 0.0)),
        sharpness=round(sharpness, 3),
        vivid_centre_fraction=round(vivid, 5),
        pose_confidence=0.0,
        visible_joints=0,
        visible_distal_joints=0,
        pose_elongation=0.0,
        triage=triage,
        reasons=tuple(reasons),
        approved=bool(decisions.get(filename, False)),
    )


def add_pose_triage(items: list[ReviewItem], model_path: Path) -> list[ReviewItem]:
    """Use pose only as an offline rejection aid; it is never generation conditioning."""
    from ultralytics import YOLO

    eligible = [item for item in items if item.triage != "reject"]
    if not eligible:
        return items
    model = YOLO(str(model_path))
    predictions = model.predict([item.path for item in eligible], device="cpu", imgsz=320,
                                conf=0.05, batch=16, verbose=False)
    updates: dict[str, ReviewItem] = {}
    for item, result in zip(eligible, predictions):
        reasons = list(item.reasons)
        confidence = visible = distal = 0
        elongation = 0.0
        if result.boxes is not None and len(result.boxes):
            best = int(result.boxes.conf.argmax())
            confidence = float(result.boxes.conf[best])
            points = result.keypoints.xy[best].cpu().numpy()
            scores = result.keypoints.conf[best].cpu().numpy()
            keep = scores >= 0.20
            visible = int(np.count_nonzero(keep))
            distal = int(np.count_nonzero(keep[[9, 10, 15, 16]]))
            if visible >= 3:
                covariance = np.cov(points[keep], rowvar=False)
                eigenvalues = np.maximum(np.linalg.eigvalsh(covariance), 1e-6)
                elongation = float(np.sqrt(eigenvalues[-1] / eigenvalues[0]))
        if confidence < 0.10:
            reasons.append("pose_not_detected")
        if visible < 14:
            reasons.append("incomplete_pose")
        if distal < 3:
            reasons.append("missing_wrists_or_ankles")
        if elongation < 1.35:
            reasons.append("compact_or_upright_pose")
        # Pose measurements can demote a candidate to review, never approve it.
        triage = "review" if reasons else "candidate"
        updates[item.filename] = replace(
            item,
            pose_confidence=round(confidence, 4),
            visible_joints=visible,
            visible_distal_joints=distal,
            pose_elongation=round(elongation, 4),
            triage=triage,
            reasons=tuple(dict.fromkeys(reasons)),
        )
    return [updates.get(item.filename, item) for item in items]


def letterbox(image: np.ndarray, width: int, height: int) -> np.ndarray:
    scale = min(width / image.shape[1], height / image.shape[0])
    resized = cv2.resize(image, (max(1, round(image.shape[1] * scale)),
                                 max(1, round(image.shape[0] * scale))),
                         interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    canvas = np.full((height, width, 3), 245, np.uint8)
    x = (width - resized.shape[1]) // 2
    y = (height - resized.shape[0]) // 2
    canvas[y:y + resized.shape[0], x:x + resized.shape[1]] = resized
    return canvas


def review_tile(item: ReviewItem, tile_width: int = 260, tile_height: int = 230) -> np.ndarray:
    image = cv2.imread(item.path)
    image_box = letterbox(image, tile_width, tile_height - 54)
    tile = np.full((tile_height, tile_width, 3), 245, np.uint8)
    tile[:tile_height - 54] = image_box
    colour = {"candidate": (30, 150, 30), "review": (0, 150, 230),
              "reject": (30, 30, 200)}[item.triage]
    if item.approved:
        colour = (0, 210, 0)
    cv2.rectangle(tile, (0, 0), (tile_width - 1, tile_height - 55), colour, 3)
    cv2.putText(tile, item.filename[:36], (5, tile_height - 36),
                cv2.FONT_HERSHEY_SIMPLEX, 0.38, (20, 20, 20), 1, cv2.LINE_AA)
    label = ("APPROVED" if item.approved else item.triage.upper())
    detail = (f"{label} J={item.visible_joints}/17 E={item.pose_elongation:.1f} "
              f"vivid={item.vivid_centre_fraction:.2f}")
    cv2.putText(tile, detail, (5, tile_height - 15),
                cv2.FONT_HERSHEY_SIMPLEX, 0.38, colour, 1, cv2.LINE_AA)
    return tile


def write_sheets(items: list[ReviewItem], destination: Path, per_sheet: int = 24) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    columns = 6
    for start in range(0, len(items), per_sheet):
        page = items[start:start + per_sheet]
        tiles = [review_tile(item) for item in page]
        blank = np.full_like(tiles[0], 245)
        while len(tiles) % columns:
            tiles.append(blank)
        rows = [np.hstack(tiles[i:i + columns]) for i in range(0, len(tiles), columns)]
        sheet = np.vstack(rows)
        cv2.imwrite(str(destination / f"sheet_{start // per_sheet:02d}.jpg"), sheet,
                    [cv2.IMWRITE_JPEG_QUALITY, 94])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--per-sheet", type=int, default=24)
    parser.add_argument("--pose-model", type=Path, default=None,
                        help="optional pose checkpoint used only for offline dataset triage")
    args = parser.parse_args()
    source = args.source.resolve()
    output = args.output.resolve()
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"refusing to overwrite non-empty output: {output}")
    output.mkdir(parents=True, exist_ok=True)

    source_manifest = source / "swimmer_manifest.json"
    records = json.loads(source_manifest.read_text())
    decisions_path = output / "decisions.json"
    decisions = json.loads(decisions_path.read_text()) if decisions_path.exists() else {}
    items = [item for record in records
             if (item := triage_item(record, source, decisions)) is not None]
    if args.pose_model is not None:
        items = add_pose_triage(items, args.pose_model)
    order = {"candidate": 0, "review": 1, "reject": 2}
    items.sort(key=lambda item: (order[item.triage], item.group, item.filename))

    counts = {state: sum(item.triage == state for item in items)
              for state in ("candidate", "review", "reject")}
    counts["approved"] = sum(item.approved for item in items)
    groups = sorted({item.group for item in items})
    manifest = {
        "source": str(source),
        "source_manifest": str(source_manifest),
        "policy": {
            "automatic_approval": False,
            "generator_controlnet": False,
            "pose_used_only_for_offline_triage": args.pose_model is not None,
            "pose_model": str(args.pose_model.resolve()) if args.pose_model else None,
            "note": ("Pose/life-jacket decisions require visual approval. The real crops are "
                     "inpainting targets; RipVIS is reserved for held-out generation tests."),
        },
        "counts": counts,
        "groups": groups,
        "items": [asdict(item) for item in items],
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2))
    if not decisions_path.exists():
        decisions_path.write_text("{}\n")
    for state in ("candidate", "review", "reject"):
        state_items = [item for item in items if item.triage == state]
        if state_items:
            write_sheets(state_items, output / "review_sheets" / state, args.per_sheet)
    print(json.dumps(counts, indent=2))
    print(f"manifest: {output / 'manifest.json'}")
    print(f"review sheets: {output / 'review_sheets'}")


if __name__ == "__main__":
    main()
