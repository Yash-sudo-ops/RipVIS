# Desktop swimmer anatomy and water observations

`manifest.json` contains only observed image facts for all 336 images. The
`underwater` list names identifiable body regions; `underwater_visibility`
distinguishes regions seen through water from regions hidden by it. Surface
water crossing a body is recorded separately as `water_covered_parts` when
submersion cannot be established. Unseen details are omitted instead of being
assigned null or uncertain values. Training decisions are in
`screening_decisions.json`. These are coarse per-image observations, not
pixel-accurate body masks. The two binary masks are previews only, and
`training_pairs.json` remains empty.
