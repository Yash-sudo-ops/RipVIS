"""
Central Configuration for the 3-Student Exploratory Benchmark Pipeline.
"""

from pathlib import Path
from dataclasses import dataclass
import os
import torch


@dataclass
class BenchmarkConfig:
    # Project Roots
    PROJECT_ROOT: Path = Path(__file__).resolve().parent
    VIDEOS_DIR: Path = Path("/home/cvl_project_ss26_dumitriu/Desktop/Videos")
    MOBDRONE_VIDEOS: Path = VIDEOS_DIR / "MOBDrone_videos" / "video_split_fullhd"
    
    # Pre-harvested source datasets
    MOBDRONE_MANIFEST: Path = Path("/home/cvl_project_ss26_dumitriu/Desktop/Yash_Dhameliya/rip_currents/crops/mobdrone_manifest.json")
    MOBDRONE_CROPS_DIR: Path = Path("/home/cvl_project_ss26_dumitriu/Desktop/Yash_Dhameliya/rip_currents/crops/mobdrone_images")
    MOBDRONE_RECOVERED_CROPS_DIR: Path = Path(os.environ.get(
        "MOBDRONE_RECOVERED_CROPS_DIR",
        "/home/cvl_project_ss26_dumitriu/Desktop/Yash_Dhameliya/rip_currents/crops/mobdrone_images_recovered"))
    YOLO11N_WEIGHTS: Path = Path(os.environ.get(
        "YOLO11N_WEIGHTS",
        "/home/cvl_project_ss26_dumitriu/Desktop/Yash_Dhameliya/rip_currents/yolo11n.pt"))
    RIPVIS_DATASET_DIR: Path = Path("/home/cvl_project_ss26_dumitriu/Desktop/Yash_Dhameliya/rip_currents/dataset")
    SEADRONE_MANIFEST: Path = Path(os.environ.get(
        "SEADRONE_MANIFEST",
        "/home/cvl_project_ss26_dumitriu/Desktop/Yash_Dhameliya/rip_currents/crops/seadrone_manifest.json"))
    SEADRONE_CROPS_DIR: Path = Path(os.environ.get(
        "SEADRONE_CROPS_DIR",
        "/home/cvl_project_ss26_dumitriu/Desktop/Yash_Dhameliya/rip_currents/crops"))
    SEADRONE_ANNOTATIONS_DIR: Path = Path(os.environ.get(
        "SEADRONE_ANNOTATIONS_DIR",
        "/home/cvl_project_ss26_dumitriu/Desktop/Yash_Dhameliya/rip_currents/dataset/annotations"))
    
    # Internal benchmark directories
    DATA_DIR: Path = PROJECT_ROOT / "data"
    SWIMMERS_DIR: Path = DATA_DIR / "seadrone_swimmers"
    BACKGROUNDS_DIR: Path = DATA_DIR / "ripvis_backgrounds"
    MASKS_DIR: Path = DATA_DIR / "background_masks"
    
    # Student Working Directories
    STUDENT_1_DIR: Path = PROJECT_ROOT / "student_1_physics_compositing"
    STUDENT_1_OUTPUTS: Path = STUDENT_1_DIR / "outputs"
    
    STUDENT_2_DIR: Path = PROJECT_ROOT / "student_2_controlled_diffusion"
    STUDENT_2_OUTPUTS: Path = STUDENT_2_DIR / "outputs"
    
    STUDENT_3_DIR: Path = PROJECT_ROOT / "student_3_temporal_flow"
    STUDENT_3_OUTPUTS: Path = STUDENT_3_DIR / "outputs"
    
    EVALUATION_DIR: Path = PROJECT_ROOT / "evaluation"
    REPORTS_DIR: Path = EVALUATION_DIR / "reports"
    YOLO_RUNS_DIR: Path = EVALUATION_DIR / "yolo_runs"
    
    # Drone Altitude to Pixel Height Calibration (GSD Empirical Mapping)
    # Strictly for Swimmers (excluding boats, buoys, surfboards)
    ALTITUDE_TO_PIXEL_HEIGHT = {
        20: (55, 75),  # 20m drone altitude
        30: (42, 58),  # 30m drone altitude
        40: (32, 46),  # 40m drone altitude
        50: (25, 38),  # 50m drone altitude
        60: (18, 28),  # 60m drone altitude
    }
    DEFAULT_SWIMMER_HEIGHT_PX: int = 38  # Target for 40m-50m typical RipVIS drone flight

    # Hardware & Performance
    DEVICE: str = "cuda" if torch.cuda.is_available() else "cpu"
    RANDOM_SEED: int = 42


config = BenchmarkConfig()
