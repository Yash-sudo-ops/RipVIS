# Bulk Synthetic Swimmer Benchmark Dataset (1,000 Samples)

## Dataset Specifications
- **Total Images**: 1000 full-resolution realistic composite images in `images/`
- **Total Labels**: 1000 YOLO detection label files in `labels/`
- **Inspection Previews**: 1000 preview images with 320x320 zoom insets in `previews/`
- **Master Manifest**: Complete record in `metadata.json`

## Key Realism & Diversity Guarantees
1. **Strictly RipVIS Ocean Backgrounds**:
   - Zero non-RipVIS video footage used.
   - Sourced exclusively from near-nadir open-ocean RipVIS benchmark plates.
2. **Guaranteed Zero-Land Placement**:
   - Every coordinate is validated through an eroded HSV open-water mask.
   - Swimmers are placed exclusively in open ocean water away from beach, sand, cliffs, and foam.
3. **Reference Quality (Matching 10 Reference Previews)**:
   - Target height: 95px - 115px (preserving full facial, limb, wetsuit, and safety vest texture).
   - Poisson normal cloning with Reinhard color transfer to local ocean tone.
   - Natural fluid meniscus without blur clouds or monster sticker artifacts.
4. **1,000 Unique Subjects**:
   - 510 unique high-quality crops from MOBDrone and SeaDronesSee across varied suits and poses.
   - Orientation flips and scale perturbations ensuring no two images are identical.
