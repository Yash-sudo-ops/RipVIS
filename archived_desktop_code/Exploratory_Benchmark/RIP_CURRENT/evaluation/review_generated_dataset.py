"""Build full-frame/zoom/mask/source review sheets for generated swimmers."""
from pathlib import Path
import argparse
import json

import cv2
import numpy as np


def _fit(image, width: int, height: int):
    canvas = np.full((height, width, 3), 235, np.uint8)
    if image is None or image.size == 0:
        return canvas
    scale = min(width / image.shape[1], height / image.shape[0])
    resized = cv2.resize(image, (max(1,round(image.shape[1]*scale)), max(1,round(image.shape[0]*scale))),
                         interpolation=cv2.INTER_AREA)
    y, x = (height-resized.shape[0])//2, (width-resized.shape[1])//2
    canvas[y:y+resized.shape[0],x:x+resized.shape[1]] = resized
    return canvas


def build(manifest_path: Path, output: Path) -> Path:
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    rows = payload["samples"] if isinstance(payload, dict) else payload
    sheets = []
    for row in rows:
        full = cv2.imread(row["image_path"])
        source = cv2.imread(row["source_crop"])
        body = cv2.imread(row["body_mask"], cv2.IMREAD_GRAYSCALE)
        ring = cv2.imread(row["contact_ring"], cv2.IMREAD_GRAYSCALE)
        x,y,w,h = row["bbox_xywh"]
        pad = max(w,h)
        zoom = full[max(0,y-pad):min(full.shape[0],y+h+pad), max(0,x-pad):min(full.shape[1],x+w+pad)]
        mask_vis = np.zeros((*body.shape,3),np.uint8)
        mask_vis[body>0] = (60,210,60); mask_vis[ring>0] = (40,180,255)
        mask_zoom = mask_vis[max(0,y-pad):min(full.shape[0],y+h+pad),
                             max(0,x-pad):min(full.shape[1],x+w+pad)]
        cells = [_fit(full,480,270), _fit(zoom,270,270), _fit(source,270,270), _fit(mask_zoom,270,270)]
        line = cv2.hconcat(cells)
        title = (f"sample {row['sample_id']} | {Path(row['source_crop']).name} | "
                 f"{row['target_extent_px']}px | {row['source_sequence']} | "
                 f"YOLO zoom={row.get('yolo11n',{}).get('zoom_person_confidence','n/a')}")
        cv2.putText(line,title,(8,24),cv2.FONT_HERSHEY_SIMPLEX,.55,(0,0,0),3,cv2.LINE_AA)
        cv2.putText(line,title,(8,24),cv2.FONT_HERSHEY_SIMPLEX,.55,(255,255,255),1,cv2.LINE_AA)
        sheets.append(line)
    output.parent.mkdir(parents=True,exist_ok=True)
    cv2.imwrite(str(output),cv2.vconcat(sheets),[cv2.IMWRITE_JPEG_QUALITY,95])
    print(output.resolve())
    return output


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("manifest",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args(); build(args.manifest,args.output)
