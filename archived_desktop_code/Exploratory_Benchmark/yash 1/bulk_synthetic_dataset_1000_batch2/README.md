# Bulk Synthetic Swimmer Benchmark Dataset - Batch 2 (1,000 More Samples)

## Dataset Specifications
- **Total Images**: 1000 full-resolution realistic composite images in `images/` (`synthetic_01000.jpg` to `synthetic_01999.jpg`)
- **Total Labels**: 1000 YOLO detection label files in `labels/` (`synthetic_01000.txt` to `synthetic_01999.txt`)
- **Inspection Previews**: 1000 preview images with 320x320 zoom insets in `previews/` (`preview_01000.jpg` to `preview_01999.jpg`)
- **Master Manifest**: Complete tracking record in `metadata.json`

## Guarantees & Realism Standards
1. **Strict Non-Repetition from Batch 1**:
   - Zero duplication with the 1,000 images in `bulk_synthetic_dataset_1000/`.
   - Incorporates 330 real SeaDronesSee validation crops never seen in Batch 1.
   - Enforces a minimum Euclidean distance of >= 80px from any Batch 1 coordinate on each RipVIS plate.
   - Varied in-plane rotation angles (-25° to +25°) and flips.
2. **Strictly RipVIS Ocean Backgrounds (Zero Land, Zero Sky)**:
   - Sourced exclusively from RipVIS benchmark videos (video_7, video_19, video_22, video_24, video_90, video_94, video_106).
   - Zero land, zero cliffs, zero breaking foam, and zero sky placements.
3. **Reference Quality (Matching 10 Reference Previews)**:
   - Calibrated target height: 95px - 115px (mean ~105px).
   - Unsharp masking prior, Reinhard ocean color transfer, and seamless Poisson normal cloning.
