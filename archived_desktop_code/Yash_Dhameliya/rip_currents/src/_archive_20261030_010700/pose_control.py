"""Verified swimmer pose templates rendered in the format expected by OpenPose ControlNet."""

import cv2
import numpy as np

from masks import interaction_mask


# OpenPose COCO-18 order: nose, neck, right shoulder/elbow/wrist, left shoulder/elbow/wrist,
# right hip/knee/ankle, left hip/knee/ankle, right eye, left eye, right ear, left ear.
FREESTYLE_LEFT = np.array([
    (-0.44, 0.00), (-0.32, 0.00),
    (-0.23, -0.14), (-0.36, -0.30), (-0.49, -0.23),
    (-0.23, 0.14), (-0.03, 0.32), (0.12, 0.21),
    (0.10, -0.075), (0.29, -0.10), (0.49, -0.13),
    (0.10, 0.075), (0.30, 0.11), (0.49, 0.14),
    (-0.455, -0.035), (-0.455, 0.035), (-0.44, -0.085), (-0.44, 0.085),
], dtype=np.float32)

FREESTYLE_RIGHT = FREESTYLE_LEFT.copy()
FREESTYLE_RIGHT[:, 1] *= -1

BREASTSTROKE = np.array([
    (-0.44, 0.00), (-0.32, 0.00),
    (-0.23, -0.14), (-0.37, -0.25), (-0.49, -0.08),
    (-0.23, 0.14), (-0.37, 0.25), (-0.49, 0.08),
    (0.10, -0.075), (0.28, -0.20), (0.47, -0.10),
    (0.10, 0.075), (0.28, 0.20), (0.47, 0.10),
    (-0.455, -0.035), (-0.455, 0.035), (-0.44, -0.085), (-0.44, 0.085),
], dtype=np.float32)

STREAMLINE = np.array([
    (-0.40, 0.00), (-0.27, 0.00),
    (-0.20, -0.12), (-0.35, -0.12), (-0.50, -0.05),
    (-0.20, 0.12), (-0.35, 0.12), (-0.50, 0.05),
    (0.10, -0.07), (0.30, -0.09), (0.49, -0.12),
    (0.10, 0.07), (0.30, 0.09), (0.49, 0.12),
    (-0.415, -0.035), (-0.415, 0.035), (-0.40, -0.085), (-0.40, 0.085),
], dtype=np.float32)

POSE_TEMPLATES = {
    "freestyle_left": FREESTYLE_LEFT,
    "freestyle_right": FREESTYLE_RIGHT,
    "breaststroke": BREASTSTROKE,
    "streamline": STREAMLINE,
}
POSE_NAMES = tuple(POSE_TEMPLATES)

# Color is positional in the Xinsir training maps.  Keep this exact order.
LIMBS = ((1, 2), (1, 5), (2, 3), (3, 4), (5, 6), (6, 7),
         (1, 8), (8, 9), (9, 10), (1, 11), (11, 12), (12, 13),
         (1, 0), (0, 14), (14, 16), (0, 15), (15, 17))

# Official ControlNet/OpenPose rainbow ordering, represented as RGB because PIL consumes the array.
COLORS = ((255, 0, 0), (255, 85, 0), (255, 170, 0), (255, 255, 0),
          (170, 255, 0), (85, 255, 0), (0, 255, 0), (0, 255, 85),
          (0, 255, 170), (0, 255, 255), (0, 170, 255), (0, 85, 255),
          (0, 0, 255), (85, 0, 255), (170, 0, 255), (255, 0, 255),
          (255, 0, 170), (255, 0, 85))


def transform_pose(template: np.ndarray, center: tuple[float, float], length: float,
                   width: float, angle_degrees: float = 0.0) -> np.ndarray:
    """Scale and rotate normalized swimmer joints around `center`."""
    points = template * np.array([length, width], dtype=np.float32)
    angle = np.deg2rad(angle_degrees)
    rotation = np.array([[np.cos(angle), -np.sin(angle)],
                         [np.sin(angle), np.cos(angle)]], dtype=np.float32)
    return points @ rotation.T + np.asarray(center, dtype=np.float32)


def render_openpose(joints: np.ndarray, size: int = 512) -> np.ndarray:
    """Render COCO-18 joints in Xinsir's documented SDXL training format."""
    canvas = np.zeros((size, size, 3), np.uint8)
    ratio = 1 if size < 500 else 2 if size < 1000 else 3 if size < 2000 else 4
    half_width = 4 * ratio
    radius = 4 * ratio
    for index, (a, b) in enumerate(LIMBS):
        p1, p2 = joints[a], joints[b]
        center = tuple(np.rint((p1 + p2) / 2).astype(int))
        length = float(np.linalg.norm(p1 - p2))
        angle = round(np.degrees(np.arctan2(p1[1] - p2[1], p1[0] - p2[0])))
        polygon = cv2.ellipse2Poly(center, (max(1, round(length / 2)), half_width),
                                  angle, 0, 360, 1)
        cv2.fillConvexPoly(canvas, polygon,
                           tuple(round(channel * 0.6) for channel in COLORS[index]),
                           cv2.LINE_AA)
    for index, point in enumerate(joints):
        cv2.circle(canvas, tuple(np.rint(point).astype(int)), radius,
                   COLORS[index % len(COLORS)], -1, cv2.LINE_AA)
    return canvas


def swimmer_subject_mask(joints: np.ndarray, size: int = 512) -> np.ndarray:
    """Loose anatomical body region used only for blending/submersion, never as the pose prior."""
    mask = np.zeros((size, size), np.uint8)
    p = lambda i: tuple(np.rint(joints[i]).astype(int))
    shoulder_width = max(16, round(np.linalg.norm(joints[2] - joints[5]) * 0.72))
    limb_width = max(9, round(shoulder_width * 0.42))
    leg_width = max(10, round(shoulder_width * 0.48))
    cv2.line(mask, p(1), tuple(np.rint((joints[8] + joints[11]) / 2).astype(int)),
             255, shoulder_width, cv2.LINE_AA)
    cv2.circle(mask, p(0), max(8, round(shoulder_width * 0.42)), 255, -1, cv2.LINE_AA)
    for a, b in ((2, 3), (3, 4), (5, 6), (6, 7)):
        cv2.line(mask, p(a), p(b), 255, limb_width, cv2.LINE_AA)
    for a, b in ((8, 9), (9, 10), (11, 12), (12, 13)):
        cv2.line(mask, p(a), p(b), 255, leg_width, cv2.LINE_AA)
    return (mask > 0).astype(np.uint8) * 255


def freestyle_controls(size: int = 512, angle_degrees: float = 0.0,
                       interaction_pad: float = 0.18):
    """Return pose RGB, subject mask, interaction mask and keypoints for one verified stroke."""
    return swimmer_controls(size, "freestyle_left", angle_degrees, interaction_pad)


def swimmer_controls(size: int = 512, pose_name: str = "freestyle_left",
                     angle_degrees: float = 0.0, interaction_pad: float = 0.18):
    """Return controls for one named, anatomically complete aerial swimming pose."""
    if pose_name not in POSE_TEMPLATES:
        raise ValueError(f"unknown pose {pose_name!r}; choose from {POSE_NAMES}")
    joints = transform_pose(POSE_TEMPLATES[pose_name], (size / 2, size / 2), size * 0.43,
                            size * 0.36, angle_degrees)
    subject = swimmer_subject_mask(joints, size)
    return render_openpose(joints, size), subject, interaction_mask(subject, interaction_pad), joints
