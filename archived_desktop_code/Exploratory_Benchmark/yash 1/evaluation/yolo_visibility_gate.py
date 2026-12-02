"""Real YOLO11n visibility measurements for generated swimmer pilots."""
from __future__ import annotations

from pathlib import Path
from typing import Dict, Tuple

import cv2
import numpy as np
from ultralytics import YOLO


class YoloVisibilityGate:
    def __init__(self, weights: Path, confidence: float = .05):
        if not weights.is_file():
            raise FileNotFoundError(f"YOLO11n weights are missing: {weights}")
        self.weights = weights
        self.confidence = confidence
        self.model = YOLO(str(weights))

    def _detections(self, image: np.ndarray, imgsz: int = 640):
        result = self.model.predict(image, imgsz=imgsz, classes=[0], conf=self.confidence,
                                    verbose=False)[0]
        if result.boxes is None or len(result.boxes) == 0:
            return []
        boxes = result.boxes.xyxy.cpu().numpy(); confs = result.boxes.conf.cpu().numpy()
        return [(box.tolist(), float(conf)) for box, conf in zip(boxes, confs)]

    def _confidence(self, image: np.ndarray) -> float:
        return max((conf for _, conf in self._detections(image)), default=0.0)

    @staticmethod
    def _iou(box, target):
        ax1,ay1,ax2,ay2=box; bx,by,bw,bh=target; bx2,by2=bx+bw,by+bh
        iw=max(0,min(ax2,bx2)-max(ax1,bx)); ih=max(0,min(ay2,by2)-max(ay1,by))
        inter=iw*ih; union=max(1,(ax2-ax1)*(ay2-ay1)+bw*bh-inter)
        return inter/union

    def inspect(self, full: np.ndarray, bbox: Tuple[int, int, int, int],
                source: np.ndarray) -> Dict[str, float | bool | str]:
        x, y, w, h = bbox
        pad = max(w, h)
        zoom = full[max(0, y-pad):min(full.shape[0], y+h+pad),
                    max(0, x-pad):min(full.shape[1], x+w+pad)]
        source_detections = self._detections(source)
        zoom_detections = self._detections(zoom)
        full_detections = self._detections(full, imgsz=1280)
        source_conf = max((c for _,c in source_detections),default=0.0)
        zoom_box, zoom_conf = max(zoom_detections,key=lambda z:z[1],default=(None,0.0))
        matched = max(full_detections,key=lambda z:self._iou(z[0],bbox),default=(None,0.0))
        full_box, full_conf = matched if matched[0] is not None and self._iou(matched[0],bbox)>.02 else (None,0.0)
        if full_box is not None:
            review_box, review_conf, review_source = full_box, full_conf, "full_frame"
        elif zoom_box is not None:
            zx=max(0,x-pad); zy=max(0,y-pad)
            review_box=[zoom_box[0]+zx,zoom_box[1]+zy,zoom_box[2]+zx,zoom_box[3]+zy]
            review_conf, review_source = zoom_conf, "mapped_zoom"
        else:
            review_box, review_conf, review_source = None, 0.0, "miss"
        return {
            "weights": str(self.weights),
            "source_person_confidence": round(source_conf, 4),
            "zoom_person_confidence": round(zoom_conf, 4),
            "full_frame_person_confidence": round(full_conf, 4),
            "review_box_xyxy": [round(v,1) for v in review_box] if review_box else None,
            "review_confidence": round(review_conf,4), "review_source": review_source,
            "passed": bool(source_conf >= self.confidence and review_conf >= self.confidence),
        }
