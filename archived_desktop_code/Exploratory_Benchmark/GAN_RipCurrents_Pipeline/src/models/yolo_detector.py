"""
YOLO Detector Dataset Formatter, Trainer, and Evaluator.
"""

from pathlib import Path
from typing import Dict, Any, List
import shutil
import yaml
import cv2
from ultralytics import YOLO
from config import config


class YOLODetectorManager:
    """Handles dataset preparation, training, and evaluation for YOLO object detectors."""

    def __init__(self, dataset_dir: Path | None = None, model_name: str = "yolo11n.pt"):
        self.dataset_dir = dataset_dir or config.YOLO_DATASET_DIR
        self.model_name = model_name
        self.yaml_path = self.dataset_dir / "dataset.yaml"

    def prepare_yolo_dataset(
        self,
        samples: List[Dict[str, Any]],
        val_samples: List[Dict[str, Any]] | None = None,
        val_split_ratio: float = 0.2,
    ) -> Path:
        """
        Structures synthetic samples into YOLO train/val directory format.
        """
        train_img_dir = self.dataset_dir / "images" / "train"
        train_lbl_dir = self.dataset_dir / "labels" / "train"
        val_img_dir = self.dataset_dir / "images" / "val"
        val_lbl_dir = self.dataset_dir / "labels" / "val"

        for d in [train_img_dir, train_lbl_dir, val_img_dir, val_lbl_dir]:
            d.mkdir(parents=True, exist_ok=True)

        if val_samples is not None and len(val_samples) > 0:
            train_items = samples
            val_items = val_samples
        else:
            split_idx = int(len(samples) * (1.0 - val_split_ratio))
            train_items = samples[:split_idx]
            val_items = samples[split_idx:]

        # Export training split
        self._write_split(train_items, train_img_dir, train_lbl_dir)
        # Export validation split
        self._write_split(val_items, val_img_dir, val_lbl_dir)

        # Write dataset.yaml
        yaml_content = {
            "path": str(self.dataset_dir.resolve()),
            "train": "images/train",
            "val": "images/val",
            "names": {0: "swimmer"},
        }

        with open(self.yaml_path, "w") as f:
            yaml.dump(yaml_content, f, default_flow_style=False)

        print(f"[YOLO] Dataset prepared at {self.dataset_dir} (Train: {len(train_items)}, Val: {len(val_items)})")
        return self.yaml_path

    def _write_split(self, items: List[Dict[str, Any]], img_dir: Path, lbl_dir: Path):
        for idx, item in enumerate(items):
            src_path = Path(item["image_path"])
            dest_img = img_dir / f"sample_{idx:05d}{src_path.suffix}"
            dest_lbl = lbl_dir / f"sample_{idx:05d}.txt"

            shutil.copy2(src_path, dest_img)

            # Convert bbox [x1, y1, x2, y2] to YOLO normalized [x_center, y_center, width, height]
            x1, y1, x2, y2 = item["bbox"]
            img_w, img_h = item["width"], item["height"]

            xc = ((x1 + x2) / 2.0) / img_w
            yc = ((y1 + y2) / 2.0) / img_h
            bw = (x2 - x1) / img_w
            bh = (y2 - y1) / img_h

            with open(dest_lbl, "w") as lf:
                lf.write(f"0 {xc:.6f} {yc:.6f} {bw:.6f} {bh:.6f}\n")

    def train(self, epochs: int = 15, batch_size: int = 8, imgsz: int = 640) -> Dict[str, Any]:
        """Train YOLO detector on the prepared dataset."""
        print(f"[YOLO] Loading model {self.model_name}...")
        model = YOLO(self.model_name)

        print(f"[YOLO] Starting training for {epochs} epochs on {self.yaml_path}...")
        results = model.train(
            data=str(self.yaml_path),
            epochs=epochs,
            batch=batch_size,
            imgsz=imgsz,
            device=config.DEVICE,
            project=str(config.OUTPUT_DIR / "yolo_runs"),
            name="gan_synthetic_detector",
            verbose=True,
        )
        return results

    def evaluate(self, model_weights_path: Path | str) -> Dict[str, float]:
        """Validate trained detector."""
        model = YOLO(str(model_weights_path))
        metrics = model.val(data=str(self.yaml_path), device=config.DEVICE)
        return {
            "mAP50": round(float(metrics.box.map50), 4),
            "mAP50_95": round(float(metrics.box.map), 4),
            "precision": round(float(metrics.box.mp), 4),
            "recall": round(float(metrics.box.mr), 4),
        }
