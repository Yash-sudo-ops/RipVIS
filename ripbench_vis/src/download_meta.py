"""Download RipBench docs, metadata, splits, tooling, and VIS labels."""
import pathlib
import urllib.request

BASE_URL = "https://huggingface.co/datasets/Irikos/RipBench/resolve/main"
OUT_DIR = pathlib.Path(__file__).resolve().parent.parent / "data" / "meta"

FILES = [
    "README.md",
    "RipBench_version_changelog.md",
    "dataset_summary_by_video.csv",
    "video_metadata.csv",
    "labels/README.md",
    "labels/video_instance_segmentation.tar.gz",
    "splits/s1.3/train.txt",
    "splits/s1.3/val.txt",
    "splits/s1.3/test.txt",
    "tooling/README.md",
    "tooling/requirements_tooling.txt",
    "tooling/eval/evaluate_classification.py",
    "tooling/eval/evaluate_detection.py",
    "tooling/eval/evaluate_obb.py",
    "tooling/eval/evaluate_semantic.py",
    "tooling/eval/results_io.py",
    "tooling/eval/video_metadata.py",
]

for rel in FILES:
    dst = OUT_DIR / rel
    if dst.exists() and dst.stat().st_size > 0:
        continue
    dst.parent.mkdir(parents=True, exist_ok=True)
    url = f"{BASE_URL}/{rel}"
    print(f"Fetching {rel}...")
    urllib.request.urlretrieve(url, dst)

print("Done. Downloaded to", OUT_DIR)
