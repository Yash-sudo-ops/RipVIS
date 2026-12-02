# High-Clarity GAN Synthetic Dataset Generation Pipeline

This standalone repository provides an **end-to-end synthetic dataset generation and benchmarking pipeline** powered by **Generative Adversarial Networks (GANs)** for aerial rip currents and water-object (swimmer) detection.

---

## 🌟 Key Features

1. **Standalone Architecture**: Operates independently with modular datasets, generators, metrics, and models.
2. **Dual-Dataset Integration**: Combines real-world ocean/rip-current backgrounds from **RipVIS** (112+ video sequences) with swimmer crops, masks, and metadata from **SeaDronesSee**.
3. **4-Region Hydrodynamic Mask Decomposition**: Models swimmer body, wake trails, foam smear, and underwater light attenuation.
4. **Conditional Gated GAN Inpainter**: Synthesizes realistic swimmers and water displacement without diffusion stochastic blur or artifacts.
5. **High-Clarity & Super-Resolution Post-Processor**: Multi-scale bilateral unsharp masking, dynamic range expansion, and local contrast enhancement to produce crisp, photorealistic imagery.
6. **Automated Annotation & YOLO Training**: Automatically generates YOLO-formatted splits, dataset configs, and trains detectors with validation metrics.

---

## 📁 Repository Structure

```
GAN_RipCurrents_Pipeline/
├── README.md                       # Project documentation
├── requirements.txt                # Python package dependencies
├── config.py                       # Global configuration
├── main.py                         # Unified CLI runner
├── src/
│   ├── datasets/                   # RipVIS & SeaDronesSee dataset loaders
│   ├── generators/                 # GAN Inpainting, 4-Region Masks, Clarity Enhancer
│   ├── metrics/                    # SSIM, PSNR, Sharpness Index Evaluators
│   ├── models/                     # YOLO dataset formatting, training & benchmarking
│   └── pipeline.py                 # Master end-to-end pipeline orchestrator
└── outputs/                        # Generated dataset, annotations & reports
    ├── synthetic_images/           # High-clarity generated image samples
    ├── annotations/                # JSON dataset annotations & bounding boxes
    ├── yolo_dataset/               # Train / Val splits for YOLO
    └── reports/                    # Quantitative fidelity & clarity metrics
```

---

## 🚀 Quick Start

### 1. Run Generation (25 High-Clarity Synthetic Images)
```bash
python main.py --num_samples 25
```

### 2. Run Full End-to-End Pipeline (Generate + Train YOLO Detector)
```bash
python main.py --num_samples 50 --train_yolo --epochs 15
```

### 3. Generate with Custom Swimmer Scale
```bash
python main.py --num_samples 30 --target_height 52
```

---

## 📊 Evaluation Metrics Computed

- **SSIM (Structural Similarity)**: Verifies natural ocean background preservation.
- **PSNR (Peak Signal-to-Noise Ratio)**: Measures high signal fidelity.
- **Sharpness Gain Index**: Quantifies edge clarity enhancement using Laplacian variance.
- **YOLO mAP@50 & mAP@50-95**: Benchmarks object detector performance on synthesized data.
