"""
Main CLI Entry Point for GAN-Based Rip Current Synthetic Dataset Generation.

Usage Examples:
    # 1. Generate 20 high-clarity synthetic samples
    python main.py --num_samples 20

    # 2. Run full end-to-end pipeline (generate + train YOLO detector)
    python main.py --num_samples 50 --train_yolo --epochs 15

    # 3. Test clarity with and without enhancement
    python main.py --num_samples 10 --no_enhance
"""

import argparse
import sys
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.pipeline import SyntheticPipelineOrchestrator


def parse_args():
    parser = argparse.ArgumentParser(
        description="High-Clarity GAN Synthetic Dataset Generation Pipeline for Rip Currents & Aerial Swimmers."
    )
    parser.add_argument(
        "--num_samples",
        type=int,
        default=25,
        help="Number of synthetic images to generate (default: 25).",
    )
    parser.add_argument(
        "--target_height",
        type=int,
        default=48,
        help="Target height in pixels for synthesized swimmers (default: 48).",
    )
    parser.add_argument(
        "--no_enhance",
        action="store_true",
        help="Disable clarity and super-resolution edge enhancement.",
    )
    parser.add_argument(
        "--train_yolo",
        action="store_true",
        help="Train YOLO object detector on the generated synthetic dataset.",
    )
    parser.add_argument(
        "--epochs",
        type=int,
        default=15,
        help="Number of YOLO training epochs (default: 15).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Random seed for reproducibility (default: 42).",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    print("================================================================")
    print("  🚀 HIGH-CLARITY GAN SYNTHETIC DATASET GENERATION PIPELINE 🚀  ")
    print("================================================================")
    print(f"• Num Samples              : {args.num_samples}")
    print(f"• Target Swimmer Height    : {args.target_height}px")
    print(f"• Clarity Enhancement      : {'Disabled' if args.no_enhance else 'Enabled (Multi-scale Sharpness + Contrast)'}")
    print(f"• Train YOLO Detector      : {args.train_yolo}")
    print(f"• Random Seed              : {args.seed}")
    print("================================================================\n")

    orchestrator = SyntheticPipelineOrchestrator()
    
    # Run batch synthesis
    records = orchestrator.run_synthesis(
        num_samples=args.num_samples,
        enable_clarity_enhancement=not args.no_enhance,
        target_height_px=args.target_height,
        seed=args.seed,
    )

    # Optional YOLO training & evaluation
    if args.train_yolo and len(records) > 0:
        orchestrator.run_yolo_benchmark(records, epochs=args.epochs)


if __name__ == "__main__":
    main()
