"""
Central Configuration for GAN-Based Rip Current & Water Object Synthetic Dataset Generation Pipeline.
"""

from dataclasses import dataclass, field
from pathlib import Path
import torch


@dataclass
class PipelineConfig:
    # Project paths
    PROJECT_ROOT: Path = Path(__file__).resolve().parent
    
    # External Dataset Sources
    YASH_ROOT: Path = Path("/home/cvl_project_ss26_dumitriu/Desktop/Yash_Dhameliya/rip_currents")
    RIPVIS_PROJECT_ROOT: Path = Path("/home/cvl_project_ss26_dumitriu/Desktop/RipVIS_project")
    
    # Backgrounds & Swimmer Crop Directories
    RIPVIS_DATASET_DIR: Path = YASH_ROOT / "dataset"
    CROPS_DIR: Path = (
        (YASH_ROOT / "crops")
        if (YASH_ROOT / "crops" / "manifest.json").exists()
        else (YASH_ROOT / "dataset" / "reference_crops")
    )
    VAL_CROPS_DIR: Path = YASH_ROOT / "dataset" / "reference_val_crops"
    VAL_IMAGES_DIR: Path = YASH_ROOT / "dataset" / "reference_val_images"
    
    # Output Directories
    OUTPUT_DIR: Path = PROJECT_ROOT / "outputs"
    SYNTHETIC_IMAGES_DIR: Path = OUTPUT_DIR / "synthetic_images"
    ANNOTATIONS_DIR: Path = OUTPUT_DIR / "annotations"
    YOLO_DATASET_DIR: Path = OUTPUT_DIR / "yolo_dataset"
    EVALUATION_DIR: Path = OUTPUT_DIR / "reports"
    
    # Generation & Target Resolution Settings
    DEFAULT_TARGET_HEIGHT_PX: int = 48    # Target pixel height of swimmers (aerial drone scale: 25-65px)
    CANONICAL_GEN_SIZE: int = 512         # High-clarity GAN generation patch size
    FINAL_IMAGE_SCALE: float = 1.0        # Background scale factor (1.0 = native 1080p/4K)
    
    # GAN Hyperparameters & Clarity Enhancement
    GAN_GENERATOR_CHANNELS: int = 64
    CLARITY_SHARPEN_ALPHA: float = 1.35   # Unsharp masking & edge crispness factor
    CLARITY_CONTRAST_ADJUST: float = 1.08 # Local contrast enhancement for water texture
    POISSON_BLENDING_GRADIENT: bool = True # Multi-band edge harmonizer
    
    # Hardware
    DEVICE: str = "cuda" if torch.cuda.is_available() else "cpu"
    NUM_WORKERS: int = 4
    SEED: int = 42


config = PipelineConfig()
