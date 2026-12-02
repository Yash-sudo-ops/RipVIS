"""
Master Unified CLI Runner for the 3-Student Exploratory Benchmark.
Executes data harvesting, Approaches A, B, C, YOLO benchmarking, and report generation in one command.
"""

from pathlib import Path
import argparse
import time

from config import config
from data.data_loader import BenchmarkDataLoader
from student_1_physics_compositing.run_approach_a import run_approach_a
from student_2_controlled_diffusion.run_approach_b import run_approach_b
from student_3_temporal_flow.run_approach_c import run_approach_c
from evaluation.train_yolo_benchmark import YOLOBenchmarkRunner
from evaluation.generate_comparison_report import ComparisonReportGenerator


def main():
    parser = argparse.ArgumentParser(description="Run complete 3-Student Exploratory Benchmark pipeline.")
    parser.add_argument("--samples_per_approach", type=int, default=15, help="Number of samples to generate per static approach.")
    parser.add_argument("--video_clips", type=int, default=3, help="Number of continuous video clips for Approach C.")
    parser.add_argument("--clip_length", type=int, default=15, help="Frames per video clip in Approach C.")
    parser.add_argument("--train_yolo", action="store_true", help="Execute automated YOLO11n downstream benchmark training.")
    parser.add_argument("--epochs", type=int, default=3, help="Number of training epochs for YOLO benchmark.")
    args = parser.parse_args()

    print("=" * 70)
    print("🚀 STARTING 3-STUDENT EXPLORATORY BENCHMARK PIPELINE")
    print("=" * 70)
    start_time = time.time()

    # 1. Data Harvesting
    print("\n[PHASE 1] Initializing Data Loader & Filtering for Swimmers...")
    loader = BenchmarkDataLoader()
    stats = loader.prepare_dataset()
    print(f"  -> Swimmers indexed: {stats['num_swimmers']} (excluding boats/buoys)")
    print(f"  -> Backgrounds indexed: {stats['num_backgrounds']}")

    # 2. Student 1: Approach A (Physical Submersion & GSD Scale)
    print("\n[PHASE 2] Executing Student 1: Approach A (Physical Submersion)...")
    res_a = run_approach_a(num_samples=args.samples_per_approach)
    print(f"  -> Approach A completed: {len(res_a)} samples")

    # 3. Student 2: Approach B (Boundary Diffusion & Wake)
    print("\n[PHASE 3] Executing Student 2: Approach B (Boundary Diffusion & Wake)...")
    res_b = run_approach_b(num_samples=args.samples_per_approach)
    print(f"  -> Approach B completed: {len(res_b)} samples")

    # 4. Student 3: Approach C (Temporal Video Swimmer Trajectory)
    print("\n[PHASE 4] Executing Student 3: Approach C (Temporal Flow Video Clips)...")
    res_c = run_approach_c(num_clips=args.video_clips, clip_len=args.clip_length)
    print(f"  -> Approach C completed: {len(res_c)} continuous video clips")

    # 5. Downstream Evaluation & Reporting
    metrics = {}
    if args.train_yolo:
        print("\n[PHASE 5] Executing Downstream YOLO11n Detector Benchmarking...")
        runner = YOLOBenchmarkRunner()
        metrics = runner.run_benchmark(epochs=args.epochs)
    else:
        print("\n[PHASE 5] Compiling Benchmark Metrics...")
        metrics_file = config.REPORTS_DIR / "benchmark_metrics.json"
        if metrics_file.exists():
            import json
            with open(metrics_file, "r") as f:
                metrics = json.load(f)

    # 6. Generate Reports & Visual Comparison Grid
    print("\n[PHASE 6] Generating Master Comparison Panel & Markdown Report...")
    report_gen = ComparisonReportGenerator()
    panel_path = report_gen.generate_visual_comparison_panel()
    report_path = report_gen.write_markdown_report(metrics)

    elapsed = time.time() - start_time
    print("\n" + "=" * 70)
    print(f"🎉 PIPELINE COMPLETED SUCCESSFULLY IN {elapsed:.1f} SECONDS!")
    print("=" * 70)
    print(f"  📊 Visual Comparison Panel: {panel_path}")
    print(f"  📄 Markdown Report:        {report_path}")
    print(f"  📁 Approach A Outputs:      {config.STUDENT_1_OUTPUTS}")
    print(f"  📁 Approach B Outputs:      {config.STUDENT_2_OUTPUTS}")
    print(f"  📁 Approach C Outputs:      {config.STUDENT_3_OUTPUTS}")
    print("=" * 70)


if __name__ == "__main__":
    main()
