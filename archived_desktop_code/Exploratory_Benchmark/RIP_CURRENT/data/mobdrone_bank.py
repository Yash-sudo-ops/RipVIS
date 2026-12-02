"""Content-verified recovered MOBDrone swimmer crops for explicit MOB experiments."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple
import json
import re

import cv2
import numpy as np

from config import config


class MOBDroneDataError(RuntimeError):
    pass


def _suffix(name: str) -> str:
    match = re.match(r"mob_crop_\d+_(.+)", name)
    if not match:
        raise MOBDroneDataError(f"Unexpected MOBDrone crop filename: {name}")
    return match.group(1)


def records() -> List[Dict[str, Any]]:
    if not config.MOBDRONE_MANIFEST.is_file():
        raise MOBDroneDataError(f"Missing MOBDrone manifest: {config.MOBDRONE_MANIFEST}")
    raw = json.loads(config.MOBDRONE_MANIFEST.read_text(encoding="utf-8"))
    metadata = {_suffix(x["crop"]): x for x in raw}
    recovered = list(config.MOBDRONE_RECOVERED_CROPS_DIR.glob("*.png"))
    if not recovered:
        raise MOBDroneDataError(f"No recovered MOBDrone crops in {config.MOBDRONE_RECOVERED_CROPS_DIR}")
    result = []
    for path in recovered:
        key = _suffix(path.name)
        item = metadata.get(key)
        if item is None:
            raise MOBDroneDataError(f"Recovered crop has no matching manifest provenance: {path.name}")
        image = cv2.imread(str(path))
        if image is None:
            continue
        source_sequence = key.rsplit("_", 1)[0]
        result.append({**item, "crop_path": str(path), "recovered_name": path.name,
                       "source_sequence": source_sequence})
    if len(result) != len(recovered):
        raise MOBDroneDataError(f"Only {len(result)}/{len(recovered)} recovered crops validated")
    return sorted(result, key=lambda x: x["recovered_name"])


def body_mask(crop: np.ndarray, min_sharpness: float = 900.0) -> Tuple[np.ndarray, Dict[str, float]]:
    h, w = crop.shape[:2]
    lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB).astype(np.float32)
    border = np.concatenate((lab[:3].reshape(-1,3), lab[-3:].reshape(-1,3),
                             lab[:,:3].reshape(-1,3), lab[:,-3:].reshape(-1,3)))
    med, std = np.median(border,axis=0), np.std(border,axis=0)+4
    distance = np.sqrt(np.sum(((lab-med)/std)**2,axis=2))
    gc = np.full((h,w),cv2.GC_BGD,np.uint8)
    margin=max(2,round(min(h,w)*.04))
    gc[margin:h-margin,margin:w-margin]=cv2.GC_PR_BGD
    likely=distance>2.5
    likely[:margin]=likely[-margin:]=False; likely[:,:margin]=False; likely[:,w-margin:]=False
    gc[likely]=cv2.GC_PR_FGD; gc[likely & (distance>4.0)]=cv2.GC_FGD
    cv2.grabCut(crop,gc,None,np.zeros((1,65),np.float64),np.zeros((1,65),np.float64),
                2,cv2.GC_INIT_WITH_MASK)
    mask=np.where((gc==cv2.GC_FGD)|(gc==cv2.GC_PR_FGD),255,0).astype(np.uint8)
    # GrabCut frequently splits an aerial swimmer at pale hands/feet because
    # those small regions are disconnected by water-coloured antialiasing.
    # Recover only strongly non-water pixels; this is deliberately stricter
    # than the GrabCut seed so low-contrast wake is not pulled into the body.
    mask[(distance > 2.35) & likely] = 255
    mask=cv2.morphologyEx(mask,cv2.MORPH_OPEN,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(3,3)))
    mask=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(3,3)))
    n,labels,stats,_=cv2.connectedComponentsWithStats(mask)
    if n<=1: raise MOBDroneDataError("empty mask")
    largest=1+int(np.argmax(stats[1:,cv2.CC_STAT_AREA]))
    largest_area=int(stats[largest,cv2.CC_STAT_AREA])
    # Keep small disconnected anatomy (hands, feet, separated limbs) while
    # rejecting isolated glints. The recovered files are already person crops,
    # so a component within their inset is part of the reviewed subject when
    # it has meaningful area and differs strongly from border water.
    keep=np.zeros((h,w),np.uint8)
    minimum=max(4,round(largest_area*.012))
    for component in range(1,n):
        area=int(stats[component,cv2.CC_STAT_AREA])
        x0,y0,cw,ch=stats[component,:4]
        if component==largest or (area>=minimum and x0>0 and y0>0 and x0+cw<w-1 and y0+ch<h-1):
            keep[labels==component]=255
    mask=keep
    ys,xs=np.where(mask>0)
    if len(ys)<30: raise MOBDroneDataError("mask too small")
    cut=bool(xs.min()<=2 or ys.min()<=2 or xs.max()>=w-3 or ys.max()>=h-3)
    contours,_=cv2.findContours(mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    (_, _),(rw,rh),_=cv2.minAreaRect(max(contours,key=cv2.contourArea))
    elong=max(rw,rh)/max(1,min(rw,rh)); fraction=float((mask>0).mean())
    sharp=float(cv2.Laplacian(cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY),cv2.CV_64F).var())
    metrics={"sharpness":sharp,"body_fraction":fraction,"elongation":float(elong),"cut":float(cut)}
    if cut or sharp<min_sharpness or fraction>.62 or elong<1.55:
        raise MOBDroneDataError(f"quality rejection: {metrics}")
    return mask,metrics


def reviewed_records() -> List[Dict[str, Any]]:
    accepted=[]
    for row in records():
        crop=cv2.imread(row["crop_path"])
        try: mask,metrics=body_mask(crop)
        except (MOBDroneDataError,cv2.error): continue
        accepted.append({**row,"mask":mask,"mask_metrics":metrics})
    if len(accepted)<5:
        raise MOBDroneDataError(f"Only {len(accepted)} clear uncut MOBDrone crops passed")
    return accepted
