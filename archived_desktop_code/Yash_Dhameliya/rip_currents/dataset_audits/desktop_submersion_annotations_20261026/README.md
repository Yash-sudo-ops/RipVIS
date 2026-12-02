# Desktop swimmer annotation audit

**Superseded:** use `../desktop_submersion_annotations_20261026_v5/manifest.json` for the current sparse factual annotations.

This folder records a conservative visual screen. No image was approved for the strict partially submerged, overhead swimmer target. `reference_only` images and masks must not be loaded into core training.

## Labels

`viewpoint`, `pose`, visible body regions, above/underwater regions, `water_crosses_body`, and `submersion` are recorded per file. Unknown means the photo or contact sheet does not establish the property. Laplacian variance is a screening score, not proof of swimmer sharpness.

## Inpainting mask rule

For a future approved image, use the original photograph as target and a broad binary ellipse/rotated rectangle around the whole person and nearby water disturbance as the white repaint region. Keep unaffected context black. The masks here demonstrate that geometry for near misses only. Do not use tight person silhouettes or infer invisible underwater limbs.

Getty preview URLs in `images_metadata.json` establish provenance, not model-training rights. Verify rights and obtain full-resolution originals before using those files for training.
