"""
Batch Generator Runner for Seamless Swimmer Imprinting.
"""

import sys
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.pipeline import SyntheticPipelineOrchestrator

if __name__ == "__main__":
    print(">>> Starting Seamless Hydrodynamic Swimmer Imprinting Pipeline...", flush=True)
    orchestrator = SyntheticPipelineOrchestrator()
    print(">>> Running batch synthesis for 10 high-realism samples...", flush=True)
    records = orchestrator.run_synthesis(
        num_samples=10,
        target_height_px=65,
        seed=42,
    )
    print(f">>> Synthesis finished successfully! Generated {len(records)} samples.", flush=True)
