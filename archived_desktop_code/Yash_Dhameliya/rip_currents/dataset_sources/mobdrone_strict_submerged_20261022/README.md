# MOBDrone strict partial-submersion subset

This folder is deliberately empty of training images. No sampled MOBDrone frame
passed the required combination of complete anatomy, visible upper body above
water, visible hips and two legs below crossing water, sharpness, and useful
drone-scale body size. Do not train from this folder until new photographs are
visually approved and added to `manifest.json`.

The official MOBDrone dataset is available at
https://aimh.isti.cnr.it/dataset/mobdrone/ under Creative Commons Attribution.
The 2026-10-22 audit used HTTP byte ranges to read four video clips, not the
243 GB image archive. Original videos were held only in temporary storage.

Masking policy for a future approved sample: keep the original real photograph
as the target; mask the complete body plus its wake and 15–30% nearby water
with a binary, non-anatomical interaction mask. Reject any pair where the mask
clips the head, hands, feet, or crossing surface wave. Training and inference
masks must use the same broad family. No mask is valid for the rejected frames.
