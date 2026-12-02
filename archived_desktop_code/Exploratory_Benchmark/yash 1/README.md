# Yash's Exploratory Benchmark Workspace (`yash 1`)

## Overview
This directory is **Yash's dedicated, independent workspace** inside `Exploratory_Benchmark`. It contains all scripts, models, data, and visual artifacts created for the research project, completely isolated from any groupmate's workspace (e.g. `RIP_CURRENT`).

---

## 📁 Workspace Structure

```
Exploratory_Benchmark/yash 1/
├── README.md                           # This workspace documentation
├── config.py                           # Self-contained configuration (points to local paths)
├── generate_final_benchmark_dataset.py # Generates 10 diverse Approach A & 10 diverse Approach B samples
├── run_all.py                          # Master orchestrator for student approaches
│
├── data/                               # Dataset bank
│   ├── mobdrone_swimmers/              # Real swimmer crops from MOBDrone & SeaDronesSee
│   ├── ripvis_backgrounds/             # Pristine RipVIS ocean backgrounds
│   └── background_masks/               # Automatic water detection masks
│
├── student_1_physics_compositing/      # APPROACH A: Physical Submersion & Scale Calibrator
│   ├── submersion_engine.py            # Optical attenuation & unsharp masking prior
│   ├── run_approach_a.py               # Pilot runner
│   └── outputs/                        # Generated Approach A images, YOLO labels, previews
│       ├── images/                     # 10 full-resolution composite images
│       ├── labels/                     # Ground-truth YOLO bounding boxes
│       └── previews/                   # 10 crisp preview images with 320x320 zoom insets
│
├── student_2_controlled_diffusion/     # APPROACH B: Swimmer-Preserving Diffusion Harmonization
│   ├── boundary_inpainter.py           # Contact boundary inpainting & fluid blend
│   ├── run_approach_b.py               # Pilot runner
│   └── outputs/                        # Generated Approach B images, YOLO labels, previews
│       ├── images/                     # 10 full-resolution composite images
│       ├── labels/                     # Ground-truth YOLO bounding boxes
│       └── previews/                   # 10 crisp preview images with 320x320 zoom insets
│
├── student_3_temporal_flow/            # APPROACH C: Temporal Flow Video Tracking
│   ├── video_tracker.py                # Trajectory simulation along rip current channels
│   ├── run_approach_c.py               # Video clip synthesizer
│   └── outputs/                        # Output videos, frames, and tracking labels
│
├── evaluation/                         # Benchmarking, Reports, and Montages
│   ├── generate_comparison_report.py   # Compiles academic comparison report & 4-panel visual
│   ├── create_diverse_montage.py       # Compiles 10-person side-by-side zoom montage (A vs B)
│   ├── train_yolo_benchmark.py         # YOLO11n evaluation pipeline
│   └── reports/                        # Saved reports and high-resolution comparison figures
│       ├── all_10_diverse_subjects_comparison.jpg  # 10 diverse subjects montage
│       ├── side_by_side_approaches_comparison.jpg  # 4-panel approach comparison
│       └── exploratory_benchmark_report.md         # Comprehensive report
│
├── Images by yash/                     # Yash's curated reference and diagnostic images
│   ├── preview_fast_crisp_1.jpg        # Reference crisp image 1
│   ├── preview_fast_crisp_2_fixed.jpg  # Fixed reference image 2 (no boundary distortion)
│   └── ...                             # Zoom crops, ablation tests, and matte comparisons
│
└── reference images/                   # Presentation-ready figures for advisor meetings
```

---

## 👥 10 Diverse Subjects Dataset

Each of the 10 samples features a distinct individual harvested from real aerial drone footage:
1. **Sample 0**: Blonde young male floating in red life vest (SeaDrone flight 4468)
2. **Sample 1**: Female swimmer signaling distress with raised arm (MOBDrone flight 0004)
3. **Sample 2**: Swimmer in full white long-sleeved rashguard (MOBDrone flight 0031)
4. **Sample 3**: Swimmer in bright yellow life jacket (SeaDrone flight 4463)
5. **Sample 4**: Freestyle swimmer with red neck trim crawling offshore (MOBDrone flight 0012)
6. **Sample 5**: Dark-haired swimmer in red vest kicking bare legs (SeaDrone flight 4463)
7. **Sample 6**: Swimmer floating horizontally in patterned swimsuit (MOBDrone flight 0011)
8. **Sample 7**: Blonde female floating on back in pink/magenta trim vest (SeaDrone flight 4478)
9. **Sample 8**: Male swimmer performing backstroke in full black wetsuit (MOBDrone flight 0004)
10. **Sample 9**: Active swimmer performing forward crawl with dark hair and bare arms (MOBDrone flight 0012)

All swimmers are placed strictly in open water away from crashing surf and rocks, preserving full realistic texture without blurring or distortion clouds.

---

## 🚀 How to Run in Yash's Workspace

Navigate to Yash's directory:
```bash
cd "/home/cvl_project_ss26_dumitriu/Desktop/Exploratory_Benchmark/yash 1"
```

### 1. Generate the 10 Diverse Subjects Dataset (Approaches A & B)
```bash
python3 generate_final_benchmark_dataset.py
```
This updates all 10 images, YOLO labels, and zoom-inset previews in `student_1_physics_compositing/outputs/` and `student_2_controlled_diffusion/outputs/`.

### 2. Generate the 10 Diverse Subjects Side-by-Side Montage
```bash
python3 evaluation/create_diverse_montage.py
```
Outputs high-res montage to `evaluation/reports/all_10_diverse_subjects_comparison.jpg`.

### 3. Generate the Master Academic Comparison Report & 4-Panel Figure
```bash
python3 evaluation/generate_comparison_report.py
```
Outputs:
- Markdown Report: `evaluation/reports/exploratory_benchmark_report.md`
- 4-Panel Figure: `evaluation/reports/side_by_side_approaches_comparison.jpg`
