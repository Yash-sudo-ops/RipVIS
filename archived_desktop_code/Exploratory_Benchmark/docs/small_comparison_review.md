# SeaDronesSee / RipVIS controlled comparison review

The comparison uses SeaDronesSee sequence `DJI_0032.MP4`, image 3493,
annotation 14930 as its held-out pose and body reference. The target is RipVIS
`video_19_frames/frame_0036.jpg`; every method uses seed 9001, placement
`(1527, 181)`, and a 90-pixel target extent. This reference sequence is absent
from crop training, crop validation, crop test, and detector evaluation.

The reviewed body mask follows the visible head, torso, arms, and legs. The
water-contact mask is a narrow ring outside the body. The untouched mask is the
complement of those two masks. All generated full frames have a maximum absolute
pixel difference of zero outside the applicable edit mask.

## Visual result

| Method | Person pixels | Full-frame review | Decision |
|---|---|---|---|
| Reference-preserving SDXL contact edit | Original SeaDronesSee pixels | Horizontal swimming/floating posture remains coherent; the swimmer contacts the surface and has no visible hard boundary at full-frame size | Pass as a **composite of a real person** |
| LoRA step 0250 | Newly generated | No recognizable person; only a weak water-coloured/dark patch | Reject |
| LoRA step 1250 | Newly generated | No recognizable person; limbs and pose cannot be assessed because the body is absent | Reject |
| LoRA step 1500 | Newly generated | No recognizable person; only disturbed water | Reject |
| LoRA step 1250 + IP-Adapter 0.35 | Newly generated, reference-conditioned | Faint dark patch, no recognizable swimmer | Reject |
| LoRA step 1250 + IP-Adapter 0.65 | Newly generated, reference-conditioned | Faint dark patch, no recognizable swimmer | Reject |

The existing SeaDronesSee LoRA is real and loads all 722 LoRA module pairs, but
its training used one generic pose label and synthetic ellipse interaction masks.
Its original 440/56 split also mixed `NorthSea_Fri_DJI_0112.MP4` and
`NorthSea_Sat_DJI_0126.MP4` between training and validation. Those facts explain
why its validation loss does not establish posture control or sequence-level
generalization.

No new large sweep or retraining was started. The failed true-generative tests
show that the next training attempt needs reviewed foreground masks and explicit
spatial or pose supervision; changing the prompt or selecting a different saved
step is not enough.
