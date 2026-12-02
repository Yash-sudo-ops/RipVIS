# Swimmer-Realism Plan & Progress Tracker

**Purpose:** single living document for *why the synthetic people-in-water still look
synthetic* and *how we fix it*. Any new session working this repo should read this
first. Append to the Progress Log; don't rewrite history.

- **Repo:** `rip_currents` · branch `swimmer-realism` (local, not pushed to `origin` = github.com/Yashd1722/rip_currents)
- **Companion memory:** `~/.claude/.../memory/ripvis-background-and-placement-bugs.md`
- **Last updated:** 2026-09-10
- **Current status:** diagnosis done; Path A (domain LoRA + native-res + degrade-match) not yet started.

### HARD CONSTRAINT (user, 2026-09-10)
The swimmer must be **generated pixel-by-pixel by the diffusion model.**
Copy-paste, Cut-Paste-Learn, and Poisson/seamless-clone are **NOT acceptable** as the
production method — they composite real reference-crop pixels. The Poisson generator
(`--generator poisson`) stays **only** as a comparison baseline for the thesis table;
it is not a candidate fix for realism. This overrides Path C below.

---

## 1. The problem

We inpaint/composite people into aerial RipVIS ocean frames to make a YOLO-training set.
Professor + user feedback across weeks: the people read as **overlaid / photoshopped**,
not genuinely *in* the water. Weeks of prompt/param/mask tuning on **base SDXL-inpainting
+ IP-Adapter** got to ~4/5 "acceptable" in cherry-picked smoke runs but never to
consistently real, and every batch still has blob / spider / manta / "same person"
failures.

---

## 2. Root-cause diagnosis (ranked — CV-engineer view)

### #1 — No domain-adapted generator *(the main reason)*
`config.USE_LORA=0`; `lora_swimmer/` is empty; we run **base SDXL-inpaint + IP-Adapter only**.
SDXL's internal prior for "person" is a large, centred, front/side-lit portrait human.
It has **almost no prior** for *a 20–120 px human seen from directly above, half-submerged,
in chop, through a compressed motion-blurred drone sensor*. At small scale it therefore
falls back to generic bright blobs with radial limbs — exactly the spider / starfish /
manta / winged-blob artifacts we have fought since the start. Prompt engineering and
guidance/strength/ip_scale tuning **cannot add a prior that isn't there.**
Every method in the literature that succeeds at this either fine-tunes on the target
domain, uses a purpose-trained insertion model, or renders in 3D with domain randomization.

### #2 — Hand-drawn geometric masks fight the model
`generate_dynamic_perspective_mask` draws a primitive stencil (capsule / trapezoid /
stick-figure). SDXL fills the **literal shape**: at 60–120 px, `cv2.line` limbs become
thin tubes, trapezoid shoulder corners become wings. POC ("Placing Objects in Context",
ECCV 2024, `naver/poc`) is explicit: the mask must come from a **real object silhouette**,
not a primitive; a primitive mask *causes* the artifacts and an extra harmonization pass
*hurts* (25 % artifacts, 71 % no improvement).

### #3 — Resolution / frequency mismatch
Swimmer generated at ~340 px in a 768 workspace, then `INTER_AREA`-downscaled and
composited into a 1920 frame where it occupies ~100 px. The generated patch carries
diffusion-crisp micro-detail and a different grain/noise spectrum than the soft,
compressed, motion-blurred background. The eye reads "two different photographs stitched
together." Feathering the alpha cannot fix a **power-spectrum** mismatch.

### #4 — Missing water-interaction physics
Real aerial swimmers show: a bright bow-wave at the head, a turbulent wake streak, a
refraction-blurred submerged body, sun-glint specular on wet skin, a displacement ring.
We drop a body onto flat water. The half-submerged opacity ramp (commit 7a12f57) is a
1-D fade, not refraction; the prompt's "wake/splash" renders generically.

### #5 — Placement & scale statistics don't match the real dataset
Real SeaDronesSee/MOBDrone swimmers: **median ~35–50 px @ 1080p**, spread across the whole
water area, often near wakes/boats/other people, many altitudes.
Ours (current): **100–205 px** (user asked for "bigger/clearer"), always in the
foam-eroded calm interior, one isolated swimmer per frame. A detector trained on this
learns "big isolated blob in calm water = person" and will miss real 30 px swimmers in
chop. Being 2–4× real size is itself a big part of the "looks wrong" signal.

### #6 — Narrow reference-crop pool
~500 crops from ~12 video sessions, dominated by orange/yellow life-vest swimmers.
IP-Adapter conditioning on this → every output is a life-vest swimmer → "same person"
perception. Low identity/pose/appearance diversity.

### #7 — Composite seam
Even POC-style Gaussian blend-back leaves a faint luminance/texture boundary on
high-frequency water. The advanced Poisson baseline has the same issue, worse.

**Priority for the "looks synthetic" symptom:** #1 ≫ #3 > #2 > #4 > #5 > #6 > #7.

---

## 3. Evidence from this repo's own history

- `USE_LORA=0` in `src/config.py:37`; `lora_swimmer/` empty; `has_lora=False`.
- Every smoke run (v1…v6, Sep 5–10) produced blob/spider/wing failures at a stable
  ~1/5 rate regardless of prompt, `strength` (0.80→0.97), `guidance` (7.0→10.5),
  `ip_scale` (0.12→0.58), mask geometry (ellipse → stick-figure → capsule).
  → the failure is **model-prior-limited**, not knob-limited.
- The one LoRA that was trained once over-learned pink (SeaDronesSee buoy colour) — a
  *data* problem (crop colour skew), fixable with balanced sampling + desaturation aug,
  not a reason to abandon LoRA. See `lora-swimmer-finetune-plan` memory.
- `padding_mask_crop` is load-bearing: without it the inpainter fills a small mask with
  *more water* (iter1–3, Sep 3). Any new pipeline must keep it.
- Manual "realism stacks" (`inject_fluid_texture_seeds`, specular, frequency-separation,
  `seamlessClone`) were tried and **removed** — they produced a grey ghost/halo on every
  frame. Do NOT re-add these. A *matched degradation* pass (§4 Path A) is different and OK.

---

## 4. The plan — which method solves it

**Per the hard constraint above, the production generator must be fully diffusion.
Path A is THE plan. Path C is a baseline only. Path B only if it is genuinely
pixel-generative (not identity-pixel-copy).**
Decide the final training set by measured YOLO mAP on real SeaDronesSee val, not by
eyeballing — but the training set itself comes from Path A.

### Path A — Domain LoRA + native-res generation + degrade-match  *(PRIMARY, feasible on 12 GB)*
1. **Fix scale first** (`person_height_at_row`): back to real stats — median ~40 px @ 1080p,
   sampled 22–90 px, full row range. If the thesis wants larger "visible" swimmers, keep a
   documented `--scale visible` flag but train on the realistic one.
2. **Real-silhouette mask** (POC): threshold/segment the *actual swimmer* in the chosen
   reference crop (GrabCut / simple bg-subtraction — `extract_swimmer_mask` already exists
   in `poisson_clone.py`), use that blob as the inpaint mask. Drop the primitive
   stick/capsule geometry. Keep a small jitter + rotation.
3. **Train the swimmer LoRA** on SDXL-inpaint: rank 16–32, ~1500–3000 steps, trigger token
   (`a1swmr`), batch 1, 768 px, on the ~500 real crops with **session-balanced sampling +
   colour-desaturation + flip/rotate/scale aug** (kills the pink over-fit). ~2–4 h on the
   shared card. `train_swimmer_lora` in `src/generators/lora.py` already exists.
4. **Generate at the true target size** — no 340 px→100 px downscale. Let `padding_mask_crop`
   zoom exactly as much as the real px size needs.
5. **Degrade-match the swimmer region only** after compositing: estimate the local
   background's blur σ + noise σ (radial power spectrum), apply matching Gaussian +
   Poisson-Gaussian grain + mild JPEG to the swimmer pixels. Fixes #3. This is a
   *per-image estimated* match, not the old fixed synthetic stack.
6. **Water interaction:** add a procedural bow-wave arc + wake streak into the mask so the
   model paints them; warp the submerged portion with a small sinusoidal displacement for
   refraction.
7. Re-run 8-img smoke → expect the blob/spider rate to drop sharply (LoRA gives the model
   the missing prior). Then 50-img filtered-yield check, then bulk.

### Path C — Simple Copy-Paste + advanced Poisson  *(BASELINE ONLY — REJECTED as a solution)*
User constraint 2026-09-10: **not acceptable** as the production method (composites real
pixels). Kept only as `--generator poisson` for the thesis "generation vs baseline" table.
`Simple Copy-Paste` (CVPR 2021) / `Cut, Paste and Learn` (ICCV 2017) are cited for context —
they show paste-based sets can train competitive detectors — but we are not using them to
build the training set. `src/generators/poisson_clone.py` (MIXED/NORMAL clone + luminance
match + feathered re-composite + swimmer-relative scale) is the baseline implementation.

### Path B — Trained diffusion insertion model  *(STRETCH — only if genuinely pixel-generative)*
- `AnyDoor` / `ObjectStitch` "teleport" the reference object by driving generation to
  reproduce its identity — the output is diffused pixels but identity-copied. Whether that
  satisfies "generate pixel-by-pixel" is a judgement call for the user; treat as borderline.
- `libcom` (bcmi, pip-installable): harmonization / `Mure_ObjectStitch` / shadow generation.
  Its *harmonization* nets operate on a pasted composite → still paste-derived → treat as
  baseline-adjacent, not a solution.
- Only pursue Path B if Path A's clean-yield is still low AND the chosen model is
  accepted as generative. Likely still needs the Path A LoRA regardless.

### Not chosen (documented for future sessions)
- **3D render + domain randomization** (DGTA-SeaDronesSee = 100k synthetic maritime images
  via a game-engine tool; "Leveraging Synthetic Data on UAVs", arXiv 2112.12252): the
  gold-standard for this exact task, but building/rigging 3D swimmer assets + an ocean
  renderer is a multi-week specialist effort. Cite as future work.
- **IC-Light / diffusion relighting**: known to distort small-object fine detail and shift
  colours (blue→red) — bad for tiny swimmers.

---

## 5. Decision criteria

| Question | Metric |
|---|---|
| Does the LoRA kill the blob/spider artifacts? | smoke: clean-anatomy rate ≥ 90 % (was ~80 %) |
| Does it look like one photo? | no visible seam/frequency step at 100 % zoom, 8/8 |
| Right for the detector? | YOLO11n trained on it: mAP@0.5 on **real** SeaDronesSee val |
| Beats the Poisson baseline? | Δ mAP vs `--generator poisson` set, same count |
| Beats real-only / helps? | mAP(real+synth) − mAP(real-only) > 0 |

Target real:synth ratio for the mixed set: literature saturates around **1:5–1:10**;
start at 1:3, sweep.

---

## 5b. Verification of the path (done 2026-09-10, two independent sources)

**Is there a ready-made model for this task? NO.** HF/Civitai only have generic
"drone photography / God's-eye-view" aesthetic LoRAs (`lordjia/drone-photography`,
`JZCGXL026-Aerial view`) — overhead *look*, no swimmer content/physics. DGTA-SeaDronesSee
is a game-engine *dataset*, not a promptable model. AnyDoor (weights out, SD2.1) teleports
the crop's identity = borderline vs "pixel-by-pixel". No swimmer/drowning generative
checkpoint exists (all drowning work is pool/underwater cameras).

**Is fine-tuning the right fix? YES — verified twice:**
- Frontiers 2026, *diffusion models for wildlife detection in aerial imagery*
  (≈ our task: "a drone photo of a humpback whale swimming in the ocean"):
  SDXL 1.0 + **LoRA rank 16 + DreamBooth**, **27 real images**, 1350 steps, batch 2 →
  2,112 synthetic → detection mAP50-95 **0.4448 → 0.4563** supplementing limited real data.
  **Synthetic-ONLY collapsed: 0.1896 vs 0.5008 real baseline** → *"synthetic imagery should
  complement rather than replace real data."*
- MS Research, *Stable Diffusion For Aerial Object Detection* (arXiv 2311.12345):
  off-the-shelf SD *"optimized for ground-level images… performs poorly"* for aerial →
  they LoRA fine-tune → **+1.2–2.7% mAP overall, +4.1% rare classes, +30% extreme**.
- Both used **less data than us (500 crops)** and got real gains. Our entire failure
  history is explained by never doing step 1 (`USE_LORA=0` throughout).

**Two hard rules this adds:**
1. YOLO trains on **REAL + synthetic MIXED**, never synthetic-only.
2. LoRA rank **16** (not 64), **session-balanced** crops (the 194-crop clip = 39% of the
   pool must not dominate), **desaturation aug** (breaks the life-vest colour over-fit).

## 6. Key references

- POC — Placing Objects in Context, ECCV 2024 · https://github.com/naver/poc
- AnyDoor, arXiv 2307.09481 · https://github.com/ali-vilab/AnyDoor
- libcom (image composition toolbox) · https://github.com/bcmi/libcom
- Diff-Harmonization · https://github.com/WindVChen/Diff-Harmonization
- Simple Copy-Paste, CVPR 2021 · https://arxiv.org/abs/2012.07177
- Cut, Paste and Learn, ICCV 2017 · https://arxiv.org/abs/1708.01642
- DreamBooth, arXiv 2208.12242 · SeaDronesSee · https://github.com/Ben93kie/SeaDronesSee
- DGTA-SeaDronesSee + "Leveraging Synthetic Data in Object Detection on UAVs", arXiv 2112.12252
- Synthetic Object Compositions, arXiv 2510.09110 (re-blend original segments to keep small-object detail)

---

## 7. Progress log (append-only)

- **2026-09-10** — Doc created. Diagnosis complete: root cause = **no domain-adapted
  generator** (base SDXL has no prior for tiny top-down half-submerged swimmers), plus
  primitive masks, resolution/frequency mismatch, missing water physics, 2–4× oversized
  scale. Decision: **Path A** (train swimmer LoRA + real-silhouette mask + native-res +
  per-image degrade-match) as primary; keep advanced Poisson (`--generator poisson`) as
  the baseline; `libcom`/AnyDoor as stretch. Nothing from Path A started yet.
  Prior work this session: prompt/placement variety (a3b7200), capsule mask + sand reject
  (7e85dc5), anti-spider negatives (5f2c08f), advanced Poisson rewrite (uncommitted:
  MIXED→NORMAL clone, swimmer-relative scale, luminance-only match, feathered re-composite).
- **2026-09-10** — User hard constraint recorded: the swimmer must be **diffusion-generated
  pixel-by-pixel**; Cut-Paste-Learn / copy-paste / Poisson are rejected as the production
  method (baseline comparison only). Path A confirmed as the single production direction.
- **2026-09-10** — Path verified twice (§5b). No ready-made model exists; LoRA fine-tune is
  the validated fix. Prep committed (72dab1d): `--lora_rank 16`, `--lora_per_session 55`
  session-balancing (500→~310 crops), rotation + HSV-desaturation aug, PROMPT aligned to
  half-submerged. **LoRA training LAUNCHED** (`--mode lora_train --lora_steps 3000
  --lora_rank 16`), log `scratchpad/runs/lora_train_20260910_121628.log`, saving best
  adapter to `lora_swimmer/`. Auto-runs a 5-img smoke with `USE_LORA=1` on completion.
  `person_height_at_row` scale revert still TODO — do it before the bulk run, not before
  the LoRA smoke (smoke just checks anatomy quality).
- **2026-09-10 — LoRA v1 result: near no-op.** rank 16 / attention-only: val_mse flat
  0.03145→0.03127 over 1750 steps (early-stopped). 8-img smoke ≈ same as no-LoRA, one gain:
  no spider blobs in that batch. Diagnosed: too little capacity + train/inference layout
  mismatch (crops were upscaled to fill the frame → LoRA learned "big centred swimmer").
  v1 adapter preserved at `lora_ckpt_step250/`.
- **2026-09-10 — LoRA v2 + degrade-match: WORKS (commit 35be52e).**
  - lora.py: rank 16→48, target += `ff.net.0.proj, ff.net.2, proj_in, proj_out`; LR 1e-4→1.2e-4.
    `_square` no longer upscales — centre-crop then pad with a synthesized flat water field
    (colour/grain from the crop border ring, feathered, no seam) so the swimmer occupies
    ~40–50% of frame, matching inference. `_swimmer_mask` shrunk 0.34/0.55 → 0.20/0.32.
  - diffusion.py `composite_generated_patch`: **degrade-match** — measure local background
    Laplacian-std (high-freq) + residual-std (grain); if the generated swimmer is >1.15×
    sharper/cleaner, Gaussian-blur + add matched grain, swimmer pixels only. Not the old
    removed synthetic stack (no seamlessClone / freq-separation / shadow rings).
  - Training: rank 48 alpha 24, 279 train / 31 session-held-out val, early-stopped step 3250,
    **best val_mse 0.0158** (v1 was 0.0313 — ~50% lower; also improved *within* the run
    0.01607→0.01579, unlike v1's flat curve). No overfitting (train noisy 0.002–0.06, val
    stable). Adapter in `lora_swimmer/` (510 MB, rank 48).
  - 8-img RipVIS smoke: **8/8 recognizable swimmers, 0 blobs / spiders / wings, 0 exhausted**
    (v1: 2/8 exhausted). ~6/8 genuinely good (arm-stroke poses, wake, integrated); zoom_03
    reads like a real SAR photo. 2 weaker (06 elongated, 07 small). Clear improvement over
    v1 and no-LoRA.
  - `config.LORA_DIR` now honours `$LORA_DIR` env (commit 55bf0da) for checkpoint A/B.
  - **NEXT:** (1) revert `person_height_at_row` 100–205px → realistic ~35–55px @1080p;
    (2) build YOLO train+eval harness (`src/models/yolo.py` exists); (3) bulk-generate a
    synthetic set with `USE_LORA=1`; (4) train YOLO11n real-only vs real+synth, compare
    mAP on real SeaDronesSee val. The mAP delta is the decision, not eyeballing.
- **2026-09-10 (late) — PIVOT to MOBDrone (user).** Steps done for SeaDronesSee then set aside:
  scale reverted (`person_height_at_row` 100-205 → ~19-69px @1920, commit); `--mode
  yolo_compare` harness added (real-only/synth-only/real+synth mAP, commit); realistic-scale
  smoke = swimmers marginal at ~40px (2/6 weak). **SeaDronesSee step-4 BLOCKED anyway: no real
  full images on disk** — only COCO annots (`dataset/annotations/instances_*.json`). Downloaded
  1202 real val images via the repo's public Tübingen WebDAV share, then **deleted them** +
  the SD1.5/animatediff HF models (~20 GB freed) because user chose to switch to MOBDrone.
  MOBDrone re-instated: `mobdrone.py`/`harvest_mobdrone.py` restored from `cc6cd84`, wired as
  `--dataset mobdrone`. MOBDrone **videos** (5.46 GB, Zenodo 5996890 — NOT the 243 GB frame
  dump) + `annotations_person_coco_classes.json` downloaded to `dataset/mobdrone/`;
  `harvest_mobdrone.py` reads frames from the videos via cv2. Redoing LoRA v2 recipe + synth
  + YOLO on MOBDrone. MOBDrone has real full frames (via videos) so its step-4 mAP IS doable.
- **2026-09-11 -- MOBDrone LoRA v1 smoke was weak** (6/8 near-invisible, mean_diff 4.2-11.7
  vs SeaDronesSee's 8.5-18.4 on the identical recipe): MOBDrone crops darker/lower-contrast,
  LoRA converged earlier (best val step 1250/4000). Fix: `strength` 0.85->0.92, `ip_scale`
  0.38->0.48 for the is_mob branch. User then flagged the harvest itself: old
  `min_bbox_height=25`/`padding_ratio=0.40` extracted crops barely bigger than the tiny
  generation target -> LoRA/IP-Adapter had almost no real detail, effectively upscaling
  near-noise. Re-harvested with `min_bbox_height=50`/`padding_ratio=0.85` (scale-matched
  supersampling: real MOBDrone detections from the sharper/closer end of the true
  distribution -- 23,697 qualify -- so the reference crop carries real detail; output scale
  at generation is untouched, `person_height_at_row` still targets real ~19-69px, the
  workspace-normalized render always downscales to that regardless of input crop size).
  600 new crops: swimmer bbox median 35->56px, crop image median ~134px (was ~60-90px).
  Also fixed `composite_generated_patch` degrade-match: was firing unconditionally and
  compounding faintness (adding matched background grain onto an already-weak swimmer) --
  now floor-protected, skipped when the swimmer's own contrast is already < 11
  (MIN_BODY_CONTRAST). Retraining LoRA v3 on the new crops now (rank 48, same recipe).
  Re-verified no pixel-copy path exists anywhere in generate_person_in_water /
  composite_generated_patch (reference_crop only ever reaches ip_adapter_image, never
  indexed as pixels); Poisson stays the only pixel-copy path, strictly separate
  (`--generator poisson` only, never the training-data default).

- **2026-09-12 -- LoRA v2 crop occupancy was shrinking, not growing, with the "bigger crop"
  fix (root-caused after user: "have you checked the results it is not good can you just
  look at those first").** `lora.py`'s `_square()` padded relative to the harvested crop's
  OWN size (fixed `pad_frac=0.55`). Raising harvest `padding_ratio` 0.40->0.85 to give the
  LoRA more real detail meant the crop itself got much bigger relative to the swimmer inside
  it, so the *second*, independent crop-relative padding in `_square()` compounded with it --
  measured occupancy actually fell 26.5%->17.6% (v1 crops -> v2 "bigger" crops), diluting the
  reconstruction-loss signal with extra water instead of concentrating it on the swimmer.
  **Fix:** `_square()` now takes `swimmer_h` and pads/crops relative to the swimmer's REAL
  bbox height, pinning occupancy to a new `TARGET_OCCUPANCY=0.42` constant regardless of
  harvest/crop size; `_swimmer_mask()` updated to match; `swimmer_h` threaded through
  `_make_pair`/`_encode_pairs`/`train_swimmer_lora` via a new `height_by_path` map built from
  `crop_records`. Verified directly: 8 varied-size MOBDrone crops (native 67-125px) all
  computed to occupancy 0.420-0.421. Retrained **LoRA v4** on the fixed pipeline (rank 48,
  4000 steps, same session-balanced recipe) -- early-stopped step 2750, best val_mse=0.0197
  @1250 (not directly comparable to v1/v2's 0.0136-0.0158: the reconstruction task itself is
  harder now, more real swimmer pixels per frame at 42% occupancy vs ~17-26% before).
  **8-img auto-smoke result: STILL WEAK** -- 6/7 near-invisible faint smudges, only 1/7
  (sample 05, red vest) clearly reads as a person. Same failure signature as v1 and v2.
  **Conclusion: the occupancy bug was real and the fix is correct, but it was not the (or
  not the only) cause of MOBDrone's faintness.** Root cause of the persistent faintness is
  still open -- do not assume another harvest/occupancy tweak will fix it; the training
  curve itself is unstable (train_mse jumps 0.0005<->0.0751 between checkpoints at rank 48
  on only 450x3 views), which points more toward LoRA capacity/LR/data-scale mismatch than
  compositing-side parameters.
- **2026-09-12 -- Half-submersion ramp was badly under-submerging (user: "make sure the
  people in water means the half body under the water" + confirmed seeing legs rendered
  ABOVE the water in real output).** In `generate_dynamic_perspective_mask`, verified by
  direct arithmetic: the opacity ramp only started fading at `hip_y ~= cy+0.19H` and floored
  at 0.12, so only 27% of the mask height faded at all, and even that fell short of looking
  submerged (56% opacity at the fade's own midpoint). Checked against the design's own cited
  reference photo (`crops/crop_21933_4463.png`): real swimmer is roughly half sharp
  (vest/head), half a faint pale blur (legs) -- the code did not match its own reference.
  **Fix:** ramp now starts at the mask's vertical center (`cy`, not `hip_y`) giving a ~50%
  fade span (verified: 48.5-50.0% across H=40/80/150), with an eased `col**1.6` curve and
  floor dropped 0.12->0.03 so the back half of the fade is genuinely faint, not just dimmed.
  Solid `generation_mask` (what SDXL paints) is untouched -- only the composite alpha changed.
  Also added a JPEG re-compression pass to `composite_generated_patch` (swimmer-region-only,
  same `MIN_BODY_CONTRAST` floor-protection as the grain match) -- real drone footage is
  heavily JPEG-compressed and a diffusion patch has none of that block/ringing texture, a
  frequency-domain tell distinct from the existing blur/grain match. Not yet re-verified on a
  fresh smoke render (queued next, after the v4 faintness root cause above is investigated --
  a half-submerged swimmer that is also nearly invisible is not a net win by itself).
  **Researched, not implemented:** public overhead-view SDXL LoRAs (Civitai `Topdown`,
  `overheadview`) could be composed as a second `diffusers` adapter alongside the swimmer
  LoRA to supply a top-down human-anatomy prior the base model lacks (this repo's own §3
  already concludes the recurring spider/blob failures are model-prior-limited, not
  knob-limited) -- flagged as the most promising untried lever if LoRA-capacity fixes alone
  don't resolve the MOBDrone faintness. Also noted: SynPoseDiv (ICIP 2025, arXiv 2405.15939)
  validates pose-diversity conditioning (e.g. ControlNet-openpose) over prompt-text-only pose
  control for aerial-view synthetic data, as a further lever if needed.
- **2026-09-12 (correction) -- the "unstable training curve" note above is wrong / overstated.**
  Checked directly: the per-checkpoint `train_mse` printed in the log is a SINGLE stochastic
  sample -- one random crop at one random timestep drawn uniformly over the full 1000-step
  noise schedule (`lora.py:364-370`), logged as-is, not averaged. Diffusion epsilon-prediction
  loss is intrinsically timestep-dependent (near t=0 the loss is ~0 almost by construction;
  near t=999 it is much larger), so a single draw swinging between 0.0005 and 0.075 across
  checkpoints is an artifact of what gets logged, not evidence of unstable optimization.
  The real health signal, `val_mse` (`_validation_mse`, averaged over ALL val crops x 4 fixed
  timesteps 150/400/650/900), was smooth and well-behaved in every run this session (v1-v4):
  monotonic improvement then a clean plateau. Retracting "LoRA capacity/LR/data-scale
  mismatch" as a suspect for MOBDrone's faintness on this basis -- the early plateau
  (step 1250/4000) is real, but it is not instability. The crop-selection contrast-blindness
  hypothesis (measured: MOBDrone crop pool has a 9% near-invisible tail vs SeaDronesSee's 0%,
  and `sample_crop_perspective_matched` has no contrast filter) remains the standing,
  unretracted explanation.
- **2026-09-12 -- User decision: deprioritize MOBDrone, SeaDronesSee is primary again.**
  After 3 rounds of fixes (occupancy, submersion ramp, JPEG match) MOBDrone's 8-img smoke
  was still 7/8 near-invisible -- user chose to stop tuning MOBDrone and return focus to
  SeaDronesSee, whose LoRA previously worked well (v2: 8/8 recognizable, ~6/8 good). No
  SeaDronesSee adapter survived on disk (lora_swimmer/ was overwritten by the MOBDrone v3/v4
  runs) -- retraining SeaDronesSee LoRA v3 now with the same recipe, benefiting from all three
  fixes made this session (bbox-relative TARGET_OCCUPANCY, submersion ramp span+floor, JPEG
  degrade-match) that the original working v2 adapter predates. MOBDrone code/data left in
  place (not deleted) in case revisited later; `--dataset mobdrone` still works.
- **2026-09-13 -- SeaDronesSee LoRA v3 confirmed trained (best val_mse 0.02325 @ step 1750)
  and MOBDrone fully removed (user decision, final).** Deleted `dataset/mobdrone/` (5.5GB),
  `crops/mobdrone_images/` + manifest, `src/datasets/mobdrone.py`, `harvest_mobdrone.py`, and
  every `MOBDrone`/`is_mob` branch in `src/datasets/__init__.py` and `src/main.py` (loader,
  smoke-test naming, RipVIS export naming, `--dataset` CLI choice now `seadronessee` only) --
  freed 5.4GB net. Re-downloaded the real SeaDronesSee val set via `harvest_seadrone_val.py`
  (145 images / 207 crops -> `dataset/reference_val_images/`, `reference_val_crops/`) so the
  `--mode yolo_compare` step is unblocked again.
- **2026-09-13 -- Explicit design spec from user: >= 25% of the swimmer's body must read as
  submerged, and the submerged part must stay CLEARLY VISIBLE, not faded to invisible.**
  Re-examined `generate_dynamic_perspective_mask`'s submersion ramp: the 2026-09-12 fix
  (fade zone = cy->low_y, ~57% of body height, floor 0.03) over-corrected the earlier
  under-submersion bug -- it fixed legs-above-water but pushed the opposite direction into
  near-invisible swimmers (matches the MOBDrone "faintness" failure mode and the "distorted
  image" complaint). **Fix:** ramp geometry now pinned to an explicit spec instead of ad hoc
  offsets -- `SUBMERSION_FRAC = 0.25` (fade zone is exactly the last quarter of the body span,
  anchored at the wedge tip `low_y`) and `RAMP_FLOOR = 0.45` (submerged end stays at 45%
  compositing opacity, not ~3%). Verified numerically across H=40/80/150px: fade zone lands
  at 25-26% of body height, floor opacity exactly 0.45, at every scale. Head/torso/hips (75%
  of body) stay fully sharp above water; only the thighs submerge and blend toward the
  background water, ghosted but still visible -- not a hard-pasted look, not invisible.
  8-image smoke test queued to visually confirm before declaring this closed.
  **LoRA fine-tuning + compositing techniques researched (web) to cross-check current
  approach against literature:**
  - *LoRA hyperparameters* -- current recipe (`lora.py`: rank 48, alpha 24, lr 1.2e-4, AdamW,
    grad-clip 1.0, early stopping, train/val split, bf16, target_modules = attention + FF +
    proj_in/out) already matches published guidance: ~1e-4 LR is reported optimal at higher
    ranks, and rank 48 sits in the "complex/domain-shifted dataset" bracket (64-256 recommended
    for genuinely different domains, 4-12 for simple style tweaks) -- maritime aerial-view
    swimmers is domain-shifted enough to justify the higher end. No change made; this was
    already correctly tuned per the Sep 10-12 session's own iteration.
  - *Overfitting/underfitting lever not yet used*: **T-LoRA** (arXiv 2507.05964, single/few-
    image diffusion customization without overfitting) found that overfitting concentrates at
    HIGH diffusion timesteps, not low ones, and applies timestep-dependent rank constraints
    (lower effective rank at high-noise timesteps, full rank near t=0) plus orthogonal adapter
    initialization. Not implemented here -- current LoRA is not showing overfitting symptoms
    on SeaDronesSee (v2/v3 both converged cleanly) -- but flagged as the standing next lever if
    a future retrain memorizes/overfits on a small crop set again.
- **2026-09-13 -- User provided two real reference photos** (`crops/crop_22011_4480.png`,
  `crops/crop_21967_4472.png`) showing the actual target look: submerged legs/hand are NOT
  faded/transparent, they read as bent (optical refraction at the surface) and cooled toward
  water tone, while staying nearly as visible as the above-water body. Recalibrated
  `composite_generated_patch`: `RAMP_FLOOR` 0.45 -> 0.70 (submerged part stays bright), added a
  sinusoidal horizontal warp + color tint + soft blur confined to the submerged zone (`submerge_t`,
  self-calibrated from the mask's own measured opacity range rather than a hardcoded floor value).
  **Regression caught and fixed same session:** the first version of the "minimum visibility"
  fix (added earlier to stop swimmers vanishing into dark water) computed a single mean-brightness
  delta over the WHOLE dilated body mask and pushed every pixel in it by a flat offset -- but
  that mask is much bigger than the actual visible person (SDXL fills most of the capsule with
  background-toned filler at small target sizes), so the flat push painted the entire oversized
  capsule a single flat tone (a hard-edged "UFO blob"), confirmed visually in a smoke test.
  Replaced with a pivot contrast-stretch around the local water color (`stretched = water_color +
  (gp - water_color) * gain`): pixels already close to water tone have ~0 deviation so the stretch
  leaves them ~0 (untouched filler), only pixels that already differ from water (the actual
  person) get amplified. Re-ran the 8-image smoke test after the fix: no oval-blob artifacts, no
  fully-invisible crops, every sample shows a distinct colored feature with a soft submerged-leg
  shadow -- closer to the reference photos but still softer/blurrier than the sharp legs in the
  real crops. Contact sheet (2 real refs + 8 synth zooms + 8 full-frame contexts) sent to user for
  direct verification. Open question for next pass: the submerged-leg SHAPE itself (not just its
  tint/opacity) is a soft blob rather than a sharp bent-leg silhouette -- may need the
  `generation_mask` wedge geometry itself refined, not just the post-process compositing.
- **2026-09-14 -- User report: "it is not good it looks like blur."** Root-caused to two
  stacked blur layers in `composite_generated_patch`: the 2026-09-13 refraction soak-blur (up
  to 55% blend of sigma=1.0) and a pre-existing degrade-match blur (sigma up to 2.0, applied
  across nearly the whole body mask once `RAMP_FLOOR`=0.70 made most of the mask count as
  `body`). Both were tuned assuming a bigger canvas; the actual native composite patch is only
  ~90-200px (SDXL's 768px output downscaled back down before compositing), so these sigmas were
  proportionally much more destructive than intended. **Fix:** removed the soak-blur entirely
  (warp + tint alone now carry the underwater look); cut degrade-match sigma cap 2.0 -> 0.6
  (multiplier 0.45 -> 0.25). Re-ran the 8-image smoke test: visibly sharper, no more soft
  "teardrop shadow" blob, 7/8 show a distinct reasonably-defined colored feature. 1/8 (sample 02,
  bright turquoise water) still reads as near-invisible -- the visibility-floor pivot-stretch
  didn't fully catch this placement; flagged for a closer look if it recurs. Contact sheet + full
  compare folder (`compare/2026-09-14_blur_fix/`) sent to user.
- **2026-09-14 -- User report: generated people still not clearly identifiable as a person even
  after the blur-layer fix.** Web research (ADetailer/hires-fix pattern, SDXL refiner docs)
  confirmed the standard cause: IP-Adapter/LoRA conditioning was drawn ONLY from the small,
  low-detail SeaDronesSee training crops (`rec["crop_path"]`) -- never from anything with real
  fine anatomical detail -- so there was no sharp signal for generation to draw on, and no
  post-processing can recover detail that was never generated. Implemented (in `src/main.py`):
  `load_reference_crop()` now substitutes one of the two real, sharp, close-up reference photos
  the user provided (`crops/crop_22011_4480.png`, `crops/crop_21967_4472.png`) for the blurry
  training crop `HQ_REFERENCE_PROB`=35% of the time. Raised IP-Adapter scale 0.36 -> 0.45
  (`diffusion.py`, the dead `is_mob` branch from the removed MOBDrone code also cleaned up here)
  so that real detail actually carries through into generation on those calls. Added an
  unsharp-mask pass on `gen_patch_native` (confined to `gen_mask_native`) to recover perceived
  edge contrast lost in the large 768px->~90-200px downscale, independent of the compositing
  blur-layer fix. **BLOCKED ON VERIFICATION:** root disk filled to near-zero (445G/468G, <15MB
  free) mid-session from causes entirely outside this project (own footprint ~11GB; the
  remaining ~355GB gap is unaccounted for by `du` and likely another process/user's data) --
  cannot run a GPU smoke test to confirm any of this visually until space is freed. Code is
  syntax-verified only.
- **2026-09-14 (later, disk freed to 7.8GB) -- Verified with a fresh 8-image smoke test.**
  Clear, substantial improvement: all 8/8 samples now show a genuinely identifiable person shape
  (visible head, life-jacket color block, body outline), including the position-02 bright-
  turquoise-water sample that had been fully invisible in every prior run this session. Best
  batch of the whole session. Contact sheet + full compare folder
  (`compare/2026-09-14_ref_conditioning_fix/`) sent to user. Not claiming this is "solved" --
  still smaller/lower-fidelity than the close-up reference photos (inherent to the 35-90px
  realistic render scale) -- but for the first time every sample clears the bar of
  "identifiable as a person."
- **2026-09-15 -- User did an image-by-image critique of the 2026-09-14 ref-conditioning batch,
  categorized as noise / degradation / blur, with per-sample findings.** Root-caused each:
  noise (grain-injection block adds raw uncorrelated per-pixel noise, reads as speckle at
  ~90-200px); degradation (JPEG re-compress's 8x8 block grid disproportionate at this scale,
  plus a residual edge halo); blur (underwater-refraction tint at 0.30 flattening submerged
  structure into a wash). Fixed all three in `composite_generated_patch`: tint 0.30->0.16,
  degrade-match blur trigger 1.15->1.3 / sigma cap 0.6->0.4, grain amplitude 6.0->2.5 +
  Gaussian-smoothed before adding, JPEG re-compress skipped below 220px native (covers every
  current sample) with quality floor raised 78->85, feather kernel widened 0.04*S->0.06*S.
  Re-verified with an 8-image smoke test: noise and degradation fixed (no mottling, no
  blockiness, no halo), blur improved but not eliminated -- submerged-zone shape is cleaner
  but still not a crisp defined silhouette, which is the harder underlying limit (small native
  patch + generation structure itself) rather than something compositing alone fully closes.
  Contact sheet + compare folder (`compare/2026-09-15_noise_degradation_blur_fix/`) sent to user.
- **2026-09-15 (later) -- Appearance diversity restored, pose fixed, water-physics prompt
  added.** A same-day intermediate fix had narrowed `_APPEARANCE` to bright-only colors to
  address "just a hand visible"; user correctly pushed back that this biases the synthetic set
  away from the real appearance distribution and hurts generalization -- reverted, dark
  wetsuit/swimsuit/bare-skin options restored. Separately found `_POSE`'s 6 arm-position
  strings had NO real effect: `generate_dynamic_perspective_mask` builds the same fixed
  capsule+head+wedge silhouette regardless of pose text, with no arm-shaped region at all, so
  varying pose just told SDXL to paint something the mask couldn't contain -- likely
  contributing to the "posture not correctly generated" complaint. Replaced with one
  `_POSE_DESC` matching actual mask geometry. Added explicit water-physics prompt cues (torso
  displacing the water, ripples, wet-skin reflections) per user request. Verified with an
  8-image smoke test (disk monitored closely throughout -- had crashed from 7.8GB to 1.3GB in
  under 2 minutes earlier the same session from external/shared-machine causes unrelated to
  this project; recovered to 12GB before this run, stayed stable throughout): diversity
  confirmed (2/8 dark-clothed), those two visibly harder to spot than bright-vest samples
  (expected, realistic tradeoff, not a bug), pose consistent across all 8, water-physics cues
  present in prompt though effect hard to isolate visually at this render scale. Contact sheet
  + compare folder (`compare/2026-09-15_diversity_pose_physics/`) sent to user.
  - *Compositing/harmonization* -- `composite_generated_patch`'s existing heuristics (mean/std
    water-color matching, high-frequency degrade-match, grain match, JPEG re-compression) are
    already a manual approximation of what the literature does with attention/latent tricks:
    HarmonPaint's MAKVS (propagate unmasked-region mean K/V into the masked region) is
    approximated here by the water-color mean/std matching step; its two-stage
    structure-then-style denoising is approximated by generation-mask (hard structure) +
    blending-mask (soft style/opacity) already being separate. No architectural change
    warranted -- the gap versus literature is in the submersion-opacity spec (fixed above),
    not the harmonization math itself.

- **2026-09-15 (later) -- Real-ESRGAN detail-restoration pass implemented and verified.**
  Recommended over 3 alternatives (accept as-is / push IP-Adapter to ~1.0 / retrain LoRA on the
  2 reference photos) because it targets the demonstrated bottleneck (generation's own detail,
  not render size) without the "pasted look" regression risk of option 2 or the slow/uncertain
  payoff of option 3. Implemented `src/generators/realesrgan_lite.py`: RRDBNet architecture
  hand-written in pure PyTorch (~100 lines) loading the official `RealESRGAN_x4plus.pth` (67MB,
  downloaded directly) -- avoids installing `realesrgan`/`basicsr`, which breaks on this
  environment's torchvision 0.20.1 (basicsr imports the removed
  `torchvision.transforms.functional_tensor`). Wired into `generate_person_in_water`: the
  swimmer patch gets a 4x-upscale-then-downscale round trip through this model instead of the
  unsharp mask (kept as automatic fallback). Verified with an 8-image smoke test, disk
  monitored closely throughout (dropped 12GB->4.4GB from the same external/shared-machine
  volatility as before, stabilized, no crash needed): no errors, "Real-ESRGAN detail pass:
  ready" confirmed in logs. **Honest verdict: modest improvement, not dramatic** -- samples 03,
  05, 07 show slightly clearer head/limb separation; sample 02 still near-invisible (a
  placement/contrast issue this pass doesn't address). Likely near the practical ceiling for
  this architecture -- SR can only hallucinate detail consistent with existing structure, and
  the tiny native footprint (~90-200px) still has little structure to work from. True HD
  clarity would need a fundamentally larger render footprint (reopening the "looks less
  altitude-realistic" tradeoff) or a different generation approach, not more enhancement of the
  current small-scale output. Contact sheet + compare folder
  (`compare/2026-09-15_realesrgan_detail_pass/`) sent to user.

---

## 8. Revised minimal plan — comparison review, 2026-09-14

This supersedes the next-step ordering in §4 for the current implementation.  It
does not change the hard constraint: production swimmer pixels must be generated
by diffusion; copy-paste and Poisson remain comparison baselines only.

### What the comparison folders establish

The six recorded batches isolate the recent changes well enough to stop adding
post-processing:

| Change | Evidence | Decision |
|---|---|---|
| Removing stacked blur and reducing tint/JPEG/grain | `2026-09-14_blur_fix` and `2026-09-15_noise_degradation_blur_fix` remove the obvious smear, speckle and blocking | Keep only a minimal degradation option; it is not the anatomy fix. |
| Sharp reference conditioning | `2026-09-14_ref_conditioning_fix` improves recognisability | Keep reference conditioning, but evaluate it with fixed inputs rather than a random 35% substitution. |
| Pose prompt and water-physics text | `2026-09-15_diversity_pose_physics` confirms that text cannot create poses outside the mask | Do not add ControlNet or more prompt variants yet. |
| Real-ESRGAN | `2026-09-15_realesrgan_detail_pass` gives only modest edge improvement | Remove it from the first experimental path; it cannot repair missing limbs or an incorrect silhouette. |

The visual limit is structural: the current inference mask is one ellipse, head
nub and tapering wedge (`generate_dynamic_perspective_mask`), so it cannot
contain separated legs or arms.  More importantly, LoRA training independently
uses a synthetic ellipse-plus-shadow mask (`_swimmer_mask` in `lora.py`).  The
model therefore learns to restore people inside an oval and is then asked at
inference to paint a capsule/wedge.  This mask mismatch is the first issue to
test, ahead of optical physics or enhancement.

### Objective

Produce a recognisable, scale-plausible top-down swimmer with the smallest model
and processing path that works.  "Learns quickly" means: use a curated and
balanced pilot, early-stop from held-out validation, and reject failed ideas
after a small fixed evaluation rather than training a larger system first.

### Phase 0 — frozen, reproducible baseline

1. Create one 20-image evaluation manifest: fixed RipVIS backgrounds, placements,
   target sizes, reference crops, random seeds and a session-held-out subset.
2. Render the current LoRA pipeline once and score each image for: recognisable
   head/torso, two plausible lower-body limbs where visible, no visible seam,
   and target-size correctness.  Record inference time and clean-anatomy rate.
3. Use this same manifest for every remaining experiment.  Do not compare two
   batches that differ in background, mask, seed and reference at the same time.

Success gate: this is only a baseline; no code path is accepted or rejected here.

### Phase 1 — real silhouette masks, no new model first

1. Build a **10–20-mask pilot bank** from diverse real swimmer crops: floating,
   freestyle/side-on, diagonal headings, dark clothing and high-visibility gear.
   Use manual cleanup after GrabCut or a lightweight segmentation workflow; do
   not introduce SAM infrastructure until this pilot proves useful.
2. Store an opaque generation silhouette and a separately feathered blend alpha
   for each mask.  Preserve arms and separated legs where the source supports
   them; do not invent them with wedges.
3. Replace the inference capsule/wedge only for this A/B experiment.  Rotate,
   scale and lightly jitter masks.  The sampled mask determines the compatible
   pose description; the prompt does not claim a pose the mask excludes.
4. Run the fixed 20-image manifest with the existing LoRA and no other change.

Success gate: clean-anatomy rate improves over the frozen baseline with no rise
in seams or failed inpainting.  If it does not, retain the baseline and inspect
mask quality before training anything.

### Phase 2 — make LoRA learn the same task

Only if Phase 1 passes, replace the training ellipse-plus-shadow masks with masks
derived from the same real-silhouette method.  Training and inference must use
the same subject geometry and occupancy.

1. Curate a fast pilot of roughly 80–120 **source-distinct**, session-balanced
   real crops.  Exclude near-duplicates and badly visible subjects.  Keep
   desaturation, flip, rotation and mild brightness augmentation.
2. Train a modest SDXL-inpaint LoRA pilot at rank 32, batch 1, 768 px, up to
   1,200 steps, validating every 200 steps on whole held-out sessions with early
   stopping.  This is intentionally a diagnostic training run, not the final
   adapter.
3. Compare its best validation checkpoint with the current adapter using the
   Phase-0 manifest.  If anatomy improves, expand to the full balanced crop
   set and continue only until validation plateaus; do not assume 3,000 steps
   are required.

Success gate: at least 90% recognisable anatomy in the fixed 20-image test and
no collapse to one vest colour or one pose.  Validation loss alone is insufficient;
the held-out render review is required.

### Phase 3 — resolution and speed, measured together

The existing pipeline enlarges a native contextual crop to a 768-pixel workspace
and downsamples it again.  Earlier evidence shows detail is not restored merely
by enlarging or by Real-ESRGAN, so do not redesign this before Phases 1–2.

With the winning mask/model combination, test 28, 36 and 44 denoising steps on
the same 20 examples.  Keep the lowest step count whose clean-anatomy score is
within one image of the 44-step run.  This is the direct way to make generation
faster without guessing.  Test native target-size bands separately (roughly
35–55 px and 56–90 px at 1920 px width); report both rather than making all
people large merely to look sharper.

### Phase 4 — only the necessary integration path

Start with exactly:

```text
diffusion output -> local colour/brightness match -> soft alpha blend
```

Keep the existing local water colour matching and feathering.  Disable the
Real-ESRGAN round trip, JPEG recompression, procedural grain, refraction warp,
depth tint and blur for the first integration evaluation.  Add back **one**
operation only when the fixed comparison identifies its specific failure:

| Observed failure | Single next experiment |
|---|---|
| clean but pasted colour | modest local colour/contrast alignment |
| hard border | adjust alpha feather or test the existing Poisson baseline for diagnosis only |
| too clean relative to camera | very small correlated grain *or* blur, never both by default |
| no water interaction | use a small diffusion inpaint envelope around the real silhouette, then softly reblend it with local water texture |

Beer–Lambert attenuation, sensor/MTF modelling, wave simulation, ControlNet and
IP-Adapter changes remain out of scope until a controlled experiment shows that
the prior phase cannot meet its gate.

### Phase 5 — detector value, not visual preference

After a stable generator is selected, generate a small, quality-screened set and
run the already available YOLO comparison on real SeaDronesSee validation:

```text
real-only vs. real + synthetic vs. Poisson baseline
```

Scale up only if real-validation mAP improves.  Synthetic-only training is not
an acceptance target.

### Files expected to change after approval

| File | Intended change |
|---|---|
| `src/generators/masks.py` | mask-bank loading, transform and separate generation/blend masks |
| `src/generators/diffusion.py` | select a real silhouette; gate expensive restoration/degradation passes for A/B testing |
| `src/generators/lora.py` | derive the inpaint training mask from each real swimmer silhouette instead of an ellipse |
| `src/main.py` | deterministic evaluation manifest and experiment settings |
| `compare/` | one named result folder per isolated experiment, each with its manifest and score sheet |

`poisson_clone.py`, camera-physics code and new ControlNet/SAM dependencies should not be
changed in the first implementation cycle.

### Implementation status — 2026-09-14

Phase 0 and the Phase-1 code path are implemented, without starting retraining:

- `--eval_seed` makes a smoke test save its background, placement, target height,
  reference crop and retry seed sequence in `debug/smoke_test_seedrone_results/manifest.json`.
- `masks.py` now has a lightweight GrabCut foreground extractor and a 16-crop real-silhouette
  pilot bank.  It is only an inpaint-region constraint; no source swimmer pixel is composited.
- Set `USE_REAL_MASK_BANK=1` to run the silhouette arm.  The legacy mask remains available
  with `USE_REAL_MASK_BANK=0` for the A/B baseline.  The bank path uses a tight subject mask
  for labels plus a low-opacity surrounding inpaint envelope, so diffusion can generate local
  displacement/ripples without turning that water region into part of the swimmer label.
- Real-ESRGAN, refraction and degradation are independently gated and default off for the
  minimal-path experiment: `USE_REAL_ESRGAN`, `USE_REFRACTION`, `USE_DEGRADATION`.

Run the first comparison with the same seed and sample count in two isolated output folders:

```bash
USE_REAL_MASK_BANK=0 python src/main.py --mode smoke_test --num_samples 20 --eval_seed 20260914 --smoke_name legacy
USE_REAL_MASK_BANK=1 python src/main.py --mode smoke_test --num_samples 20 --eval_seed 20260914 --smoke_name real_mask_bank
```

At implementation time the host had no usable NVIDIA driver, so this render has not been
started; CPU/no-pipeline output would not be evidence for or against the mask-bank experiment.

### GPU result — 2026-09-15

GPU access was restored and the fixed-seed legacy run completed with 19 valid placements
(one of 20 requested backgrounds had no eligible calm-water placement).  The first
real-mask-bank run was externally interrupted after two images, so two three-image logged
diagnostics were used instead.

- The first diagnostic confirmed that the real-mask path runs correctly but that the original
  143-token prompt was truncated by CLIP.
- The second diagnostic used a 61-word prompt with water-displacement terms retained and a
  wider interaction envelope.  It produced more visible local change, but visual review still
  found inconsistent physical water: one weak wake, one triangular/unnatural disturbance and
  one nearly invisible interaction.  It does **not** satisfy the professor's criterion that the
  swimmer must look embedded in physically plausible water.

Decision: reject mask-plus-prompt water interaction as a production solution and do not run the
remaining 17 images.  The next experiment must learn real swimmer-and-water interaction jointly:
curate real silhouette **and adjacent disturbed-water** masks, use those same masks in LoRA
training and inference, then evaluate a small held-out render set before bulk generation.
## Research-backed correction for distortion, noise, and unreadable swimmers (2026-09-23)

The latest `realism_v4` and generalized-pilot contact sheets show three distinct
failure modes: (1) the person occupies too few final pixels, (2) a single broad
inpaint pass collapses limbs while trying to synthesize the wake, and (3) the
postprocess amplifies low-frequency water texture as noise. These should be
measured separately rather than treated with a stronger sharpen filter.

### What the literature changes in this project

* **Structure must guide the early inpainting steps.** StrDiffusion reports that
  sparse structure is most useful early in denoising and dense texture is more
  useful later; this directly supports a two-pass design: an anatomy pass with a
  tight subject mask, followed by a low-strength water-ring pass. One broad mask
  should not repaint the body and wake simultaneously. See [Structure Matters:
  Tackling the Semantic Discrepancy in Diffusion Models for Image Inpainting](https://openaccess.thecvf.com/content/CVPR2024/html/Liu_Structure_Matters_Tackling_the_Semantic_Discrepancy_in_Diffusion_Models_for_CVPR_2024_paper.html).

* **Harmonization is a learned foreground/background problem, not a fixed
  brightness offset.** Deep harmonization work models illumination and texture
  differences using the background as context; linear-color-space harmonization
  also shows why matching RGB means alone can leave an obvious seam. Our current
  color matching should therefore be limited to a narrow transition ring and
  evaluated in linearized RGB/Lab space. See [Deep Image Harmonization with
  Learnable Augmentation](https://openaccess.thecvf.com/content/ICCV2023/html/Niu_Deep_Image_Harmonization_with_Learnable_Augmentation_ICCV_2023_paper.html)
  and [Learning Image Harmonization in the Linear Color
  Space](https://openaccess.thecvf.com/content/ICCV2023/html/Xu_Learning_Image_Harmonization_in_the_Linear_Color_Space_ICCV_2023_paper.html).

* **Restoration must match the real camera degradation.** Restoration research
  uses a controlled sequence of blur, resize, noise, and JPEG degradation rather
  than arbitrary per-pixel noise. We should train/evaluate this as a separate
  full-crop restoration step and never add grain to the generated subject just
  because it is sharp. See [Photo-Realistic Image Restoration in the Wild with
  Controlled Vision-Language Models](https://arxiv.org/abs/2404.09732).

### Revised implementation order

1. **Geometry audit:** render the same fixed eight placements with the tight
   subject mask and save the 768px canvas, native crop, and final crop. Reject a
   checkpoint if the subject mask covers less than 8% of the diffusion canvas or
   if its final bounding box is below the documented 22--90px target range.
2. **Anatomy pass:** use the tight mask only, `strength=0.62--0.70`, 50--60
   denoising steps, and the shared neutral prompt. Keep the water outside the
   subject mask untouched. This is the pass that must make a recognizable head,
   torso, arms, and separated legs.
3. **Water pass:** derive a one-to-three-pixel native ring outside the subject
   mask and dilate it only in the direction of the measured wake. Inpaint this
   ring at `strength=0.25--0.35`, with a short prompt about ripples, wake, and
   water displacement. Composite it at low opacity so it cannot overwrite the
   anatomy pass.
4. **Harmonization:** use local linear/Lab statistics only in the transition
   ring, then feather the alpha from the actual generated subject boundary.
   Remove global pivot contrast stretching; it turns empty mask pixels into
   flat halos when anatomy is weak.
5. **Restoration:** disable generic subject-only grain, JPEG, and sharpening for
   the first comparison. If the background is genuinely softer, apply one mild
   full-crop camera degradation after compositing. Compare fixed-seed outputs
   before enabling any learned super-resolution model.
6. **Acceptance test:** require all eight fixed samples to pass three human
   checks—recognizable person, no doubled/duplicated limbs, and water texture
   crossing the boundary naturally. Mean pixel difference and YOLO confidence
   alone cannot certify realism.

This order addresses the observed causes directly and gives each change an
isolated experiment. It also keeps the generator fully diffusion-based: real
swimmer pixels remain training data only, while testing supplies geometry and
text but no reference-person image.

## Person-shaped mask experiment (2026-10-26)

Goal: partly submerged swimmers for *any* person/pose/placement, generated by SDXL (no
copy-paste), with a person-shaped inpaint mask that also yields labels.

**Findings before changing anything**
- `candidate_03` (candidate09 profile) was one fixed setup: hardcoded spot (1004, 743), seed,
  ellipse mask copied from another run, same prompt for all five candidates (the pose texts were
  never sent). It does not show generalisation.
- Training masks were detector *rectangles*; inference masks were *ellipses* (mismatch).
- The candidate09 LoRA saw 25 images, lr 5e-6, log ends at step 825/3000; val loss moved 0.6%.
  `partial_swimmer_reference_full_20261026` stopped at step 125/1600.

**What was built** (all new files; nothing deleted)
- `src/build_person_mask_pairs.py`: YOLO11-seg silhouette (tight) + wake ring per Desktop photo.
  Submerged swimmers are often labelled bird/dog by COCO models, so an any-class fallback is used
  (flagged `non_person_class:*`). `classes=None` must be explicit (ultralytics reuses prior args).
  Output `dataset_sources/desktop277_person_masks_20261026_v3` (v1/v2 kept; v1/v2 had the
  class-filter bug).
- `src/select_person_mask_pairs.py`: confidence/fill filter + manual excludes
  (`dataset_sources/person_mask_manual_excludes_20261026.json`) -> 105 pairs (92 train / 13 val),
  `dataset_sources/desktop277_person_masks_selected_20261026_b`.
- `src/build_eval_manifest.py` + `src/render_eval_manifest.py`: frozen 20-case manifest (8 videos,
  swimmer 38-90 px, 8 pose texts, fixed seeds); `--mask-mode ellipse|silhouette` (silhouette =
  warped real silhouette + ring as inpaint region only; YOLO bbox/polygon labels from it).
- `src/eval_person_counts.py`: person count per generated window + label-box IoU.
- LoRA `trained_models/person_mask_lora_20261026` (rank 32, lr 1e-4, 768 px, best step 1750,
  val 0.1525; early-stopped 2750).

**Results (same 20 cases; exactly-one-person by YOLO11-seg)**

| run | exactly 1 | >=2 | label IoU>=0.5 |
|---|---|---|---|
| baseline candidate09 LoRA, ellipse | 19 | 1 | - |
| baseline desktop277 LoRA, ellipse | 17 | 3 | - |
| new LoRA, ellipse | 14 | 6 | - |
| new LoRA, silhouette | 10 | 8 | 17 |
| new LoRA, silhouette + one-person guard | 13 | 3 (4 zero) | 14 |
| new LoRA, silhouette + guard, LoRA scale 0.6 | 18 | 2 | 16 |

Visual review: the last run gives mostly single swimmers following the mask geometry (pose
diversity far higher than the ellipse runs) with usable labels, but **partial submersion is not
achieved** - subjects read as floating/diving above the surface; clothing is biased to bikinis
(training set is mostly floating women); case_12 still has two people. Detector counts are a
screen, not a realism score.

**Not done / next:** data that actually shows water crossing the body in nadir view (balance the
training set, drop portraits), caption/prompt consistency, then retrain; consider a water-ring
mask that includes visible wake only. Deleted tracked files under `src/generators|datasets|models`
(uncommitted) were left as they were.

### Correction and anatomy-first pipeline (2026-10-27)

**The balanced-LoRA / real-silhouette-mask path was wrong for the goal.** User review: "it is
half person and it looks copy-pasted". Confirmed on `eval_fix_v1_neutral_tight_20261027`: every
swimmer is a head + bright vest with no legs, and all look alike (yellow helmet, orange vest).
Causes: (1) silhouettes taken from real photos only cover the *visible* body, so submerged
legs are missing from every mask; (2) the SeaDronesSee training crops show a handful of people,
which the LoRA memorised. The earlier note that the balanced LoRA at scale 0.6 was "the first
set with real submersion" is true for water texture but wrong for anatomy; person-detector
counts (0 found in 7-15 of 20) were a warning sign, not noise.

**What works (new files, `src/render_anatomy_first.py`, `src/waterline_sweep.py`):**
1. Anatomy pass with the candidate09 LoRA (`sdxl_submerged_lifejacket_full_20261012`, scale 0.9)
   over a broad ellipse; best of 3 seeds chosen by YOLO11-seg (exactly one person in the edit
   region) + YOLO11-pose (max body keypoints).
2. Person mask comes from the *generated* swimmer (YOLO11-seg), giving full-body labels and the
   head -> feet axis (pose keypoints, silhouette-area fallback).
3. Waterline pass: SDXL re-inpaints the lower ~70% of the body behind a wavy waterline
   (strength 0.60, falling back to 0.50 / 0.40 if verification fails), prompt calibrated to the
   user-approved candidate09 #17/#19 look (body seen through translucent water, caustics,
   refraction, both legs visible). Verified per case: one person, keypoints within 4 of the
   anatomy pass; otherwise the clean anatomy pass is kept (fixed after the first full run).

**Result, same 20-case manifest** (`generated_images/eval_anatomy_first_final_20261027`):
20/20 cases have exactly one person in the anatomy pass; 18/20 with >=15 of 17 keypoints;
waterline verified 19/20. Lower-body/upper-body visibility ratio (lower = more submerged)
median 0.86 -> 0.79; share clearly submerged (<0.75) 30% -> 40%. Visual review against
candidate09 #17/#19 (`generated_images/comparison_vs_reference_20261027.jpg`): most cases
read as complete swimmers seen through the water. Weak: case 5 (ghostly blur; this run kept
the failed attempt - code since fixed to fall back to the anatomy pass), cases 10 and 13
(messy limbs although the detector passed them), submersion still a little brighter/shallower
than the references. The detector is a screen, not a judge.
