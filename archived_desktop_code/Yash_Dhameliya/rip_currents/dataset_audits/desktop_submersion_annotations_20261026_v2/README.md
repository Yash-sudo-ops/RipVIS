# Desktop swimmer annotation audit

**Superseded:** use `../desktop_submersion_annotations_20261026_v5/manifest.json` for the current sparse factual annotations.

This folder records a conservative visual screen. No image was approved for the strict partially submerged, overhead swimmer target. `reference_only` images and masks must not be loaded into core training.

## Labels

`viewpoint`, `pose`, visible body regions, above/underwater regions, `water_crosses_body`, and `submersion` are detailed only for images checked at native size. Null means a rejected or screened image was not given a detailed anatomy annotation. Uncertain means that even native inspection could not establish the property. Neither value is a trainable label. Laplacian variance is a screening score, not proof of swimmer sharpness.

## Inpainting mask rule

For a future approved image, use the original photograph as target and a broad binary ellipse/rotated rectangle around the whole person and nearby water disturbance as the white repaint region. Keep unaffected context black. The masks here demonstrate that geometry for near misses only. Do not use tight person silhouettes or infer invisible underwater limbs.

`training_pairs.json` is intentionally empty. This audit is not wired into the LoRA trainer; it cannot teach the model until suitable real images are approved and the training loader consumes their actual photograph, caption, and broad mask.

Getty preview URLs in `images_metadata.json` establish provenance, not model-training rights. Verify rights and obtain full-resolution originals before using those files for training.
