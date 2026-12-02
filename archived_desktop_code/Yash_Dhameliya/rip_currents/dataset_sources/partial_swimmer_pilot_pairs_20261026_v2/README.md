# Partial-swimmer SDXL pilot pairs

`pairs.json` lists 12 real-photograph targets, truthful captions, aligned
binary inpainting masks and source provenance. White mask pixels are generated
by the inpainting model; black pixels preserve the original context. Original
Desktop and SeaDronesSee files were not edited.

The 10/2 train-validation split separates source groups. This is a small
technical pilot, not a final approved dataset: some targets are low-resolution
stock previews, training rights for the Desktop images are unverified, and the
photos do not consistently show complete anatomy with the intended surface
crossing. Review `previews/training_pairs.jpg` before reuse.
