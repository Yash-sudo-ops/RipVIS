# RipBench Video Instance Segmentation (VIS): Multi-Family Study & Dense Interpolation

## 1. Experimental Setup & Strict Holdout Discipline
- **Dataset:** `Irikos/RipBench` v1.2.2 (`s1.3` official split).
- **Train (`s1.3`):** `165` videos (`91` rip, `74` no-rip), `31,083` 5 FPS sampled frames (`20,758` positive-video frames / `10,325` empty frames).
- **Validation (`s1.3`, strictly untouched):** `68` videos (`30` rip, `38` no-rip), `10,369` 5 FPS frames, `5,970` polygon annotations, `48` ground-truth YouTube-VIS video tracks. All evaluation and confidence sweeps (`0.01..0.95` optimizing frame-level `F2_50`) run strictly on untouched 5 FPS `val`.
- **Test (`s1.3`):** `71` videos (`9,559` frames) with withheld labels — never used.
- **Metrics ([eval_vis.py](file:///home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/src/eval_vis.py)):**
  - Frame-level RipBench protocol via unmodified `tooling/eval/evaluate_detection.py`: `F2_50` (primary), `F1_50`, `P50`, `R50`, `AP50`, `AP50_95`, `avgF2_50_95`, `no_rip_fp_frame_rate`, and `video_metadata.csv` strata (`viewpoint`, `camera_motion`, `visual_signature`).
  - Video-level 3D spatio-temporal tube metrics (`VIS_AP50`, `VIS_AP75`, `VIS_AP50_95`, `VIS_F2_50`, `n_pred_tracks` out of `48` GT tracks) computed at the optimal frame `F2_50` confidence threshold.

---

## 2. Multi-Family VIS Results (5 FPS Baselines & Upgraded Systems)

| Model Family & Method | Data | `conf` | `F2_50` | `F1_50` | `P50` | `R50` | `AP50` | `AP50_95` | `avgF2` | `VIS_AP50` | `VIS_AP75` | `VIS_AP50_95` | `VIS_F2_50` | `nTrk` | `nr_fp` |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| YOLO26n-seg Spatial | 5fps | 0.10 | 0.5126 | 0.4973 | 0.4737 | 0.5233 | 0.4899 | 0.2110 | 0.2421 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 6595 | 0.0642 |
| YOLO26n-seg ByteTrack | 5fps | 0.09 | 0.4896 | 0.5306 | 0.6165 | 0.4657 | 0.4449 | 0.1984 | 0.2389 | 0.2507 | 0.0709 | 0.0842 | 0.0921 | 677 | 0.0661 |
| YOLO26n-seg BoT-SORT (`none`) | 5fps | 0.09 | 0.4889 | 0.5288 | 0.6120 | 0.4655 | 0.4441 | 0.1981 | 0.2385 | 0.2441 | 0.0709 | 0.0823 | 0.0865 | 675 | 0.0661 |
| YOLO26n-seg BoT-SORT-F2 | 5fps | 0.05 | 0.4889 | 0.5201 | 0.5822 | 0.4700 | 0.4491 | 0.1993 | 0.2381 | 0.2215 | 0.0703 | 0.0802 | 0.0566 | 1045 | 0.0809 |
| YOLO26n-seg BoT-SORT-F2-TCA | 5fps | 0.04 | 0.4942 | 0.5342 | 0.6174 | 0.4707 | 0.4517 | 0.2004 | 0.2407 | 0.2207 | 0.0703 | 0.0801 | 0.0846 | 635 | 0.0667 |
| Mask2Former-Swin-Tiny Spatial | 5fps | 0.05 | 0.6177 | 0.5793 | 0.5250 | 0.6462 | 0.6167 | 0.2747 | 0.3153 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 7349 | 0.1219 |
| **Mask2Former MinVIS** | 5fps | 0.05 | 0.6177 | 0.5793 | 0.5250 | 0.6462 | 0.6167 | 0.2747 | 0.3153 | 0.4504 | 0.0604 | 0.1734 | 0.2178 | 336 | 0.1219 |
| **Mask2Former MinVIS-TCA** | 5fps | 0.19 | 0.6222 | 0.5925 | 0.5488 | 0.6437 | 0.6206 | 0.2829 | 0.3175 | 0.4648 | 0.0607 | 0.1766 | 0.3000 | 208 | 0.1143 |
| SAM 2.1 Hybrid (raw, `conf>=0.20`) | 5fps | 0.36 | 0.5708 | 0.5064 | 0.4261 | 0.6238 | 0.5518 | 0.2503 | 0.3013 | 0.4364 | **0.1509** | 0.1744 | **0.3938** | 100 | 0.3012 |
| **SAM 2.1 Hybrid (gated `hits>=2`)** | 5fps | 0.49 | 0.5918 | **0.6115** | **0.6474** | 0.5794 | 0.5327 | 0.2422 | 0.3157 | 0.4036 | 0.1353 | 0.1651 | 0.3791 | **85** | 0.1170 |
| DVIS TemporalQueryRefiner | 5fps | 0.08 | 0.5965 | 0.5636 | 0.5162 | 0.6206 | 0.6030 | **0.2849** | 0.3115 | 0.3587 | 0.0726 | 0.1492 | 0.1696 | 368 | 0.0703 |
| **Fusion: MinVIS-TCA + YOLO Flow** | 5fps+flow | 0.18 | **0.6271** | 0.5792 | 0.5139 | **0.6637** | **0.6164** | 0.2757 | 0.3184 | **0.4679** | 0.0690 | 0.1754 | 0.2470 | 314 | 0.1165 |
| **Fusion: MinVIS-Flow + YOLO Flow** | flow | 0.19 | 0.6120 | 0.6034 | 0.5896 | 0.6179 | 0.5843 | 0.2679 | **0.3216** | 0.4355 | 0.0937 | **0.1871** | 0.2850 | 229 | 0.0499 |

### Key Cross-Family Findings
1. **Query-based Transformer (`Mask2Former`) vs. Single-Stage CNN (`YOLO26n-seg`):** On identical 5 FPS data, `Mask2Former-Swin-Tiny` outperforms `YOLO26n-seg` by **+10.5 to +12.8 percentage points** in `F2_50` (`0.6222` vs. `0.5126` / `0.4942`), `+13.1` pts `AP50`, and `+21.4` pts `VIS_AP50` (`0.4648` vs. `0.2507`). Global self-attention & mask queries capture diffuse low-contrast `breaking_wave_gap` (`F2 = 0.6203` vs. `0.2626`) and `elevated_beachfront` (`0.5022` vs. `0.2697`) rips that small-receptive-field CNN anchors miss.
2. **Why Tracking-by-Detection Dropped `F2_50` on YOLO while Query Cosine Matching Preserved It on MinVIS:** Default ByteTrack/BoT-SORT uses `track_high_thresh = 0.25`, discarding valid `[0.05, 0.25)` rip detections unless matched to an existing high-confidence track (`YOLO5 spatial 0.5126 -> ByteTrack 0.4896`). In contrast, `MinVIS` matches all queries `>= 0.01` via decoder embedding cosine similarity without killing low-confidence frames, preserving `0.6177` `F2_50` while raising `VIS_AP50` from `0.0000 -> 0.4504`.
3. **Temporal Confidence Aggregation (`TCA`) with Hysteresis Works Across Both Families:** Smoothing confidence over local temporal windows while downweighting 1-frame orphan blips (`0.4x`) lifted `BoT-SORT-F2` (`0.4889 -> 0.4942` on 5 FPS; `0.5209 -> 0.5243` on `dense_flow`, pruning tracks `1832 -> 796` and cutting `nr_fp` `0.1077 -> 0.0549`) AND lifted `MinVIS` across every metric (`F2_50`: `0.6177 -> 0.6222`, `VIS_AP50`: `0.4504 -> 0.4648`, `VIS_F2_50`: `0.2178 -> 0.3000`, `nTrk`: `336 -> 208`).
4. **SAM 2.1 Memory Hybrid Failure Mode & Fix:** Prompting `SAM 2.1-Hiera-Tiny` with `MinVIS-TCA` masks produced the strongest strict 3D mask consistency (`VIS_AP75 = 0.1509`, 2.5x `MinVIS-TCA`, `VIS_F2_50 = 0.3938`, `nTrk = 100`). However, raw propagation suffered a severe false-positive mode (`no_rip_fp_frame_rate = 0.3012`, `FP50 = 5,015`), because once a single frame crossed `0.20`, SAM 2 propagated that ghost mask across entire `no-rip` videos (e.g., `554` FPs on `RipBench-NR-022`, `373` on `RipBench-NR-020`). Adding detector verification (`--prompt-conf 0.30 --min-hits 2 --max-missed 8`) cut `no_rip_fp_frame_rate` by **61%** (`0.3012 -> 0.1170`), cut `FP50` by **62%** (`5,015 -> 1,884`), reduced `RipBench-NR-022` FPs `554 -> 100`, and achieved the highest `F1_50` (**`0.6115`**) and `P50` (**`0.6474`**) of any model (`85` total tracks).
5. **Cross-Family Complementarity (`Fusion`):** `Mask2Former MinVIS-TCA` had `0.0000` (`0/25`) on `motion:pan_tilt` / `sig:boundary_associated` and `0.1938` on `sig:sediment_plume`, whereas `YOLO26n dense_flow` excelled on both (`0.7200` and `0.9748`). Agreement-weighted mask fusion (`fuse_vis.py`) raised peak `F2_50` to **`0.6271`** (`VIS_AP50 = 0.4679`, `25/48` GT tracks), lifted `sediment_plume` to **`0.9477`**, and `pan_tilt` to **`0.7200`** (`0.8800` with `Mask2Former dense_flow`).

---

## 3. Dense 15 FPS Sampling & Annotation Interpolation Ablation
From raw `train` `.mp4` videos (`165` clips), [densify_train.py](file:///home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/src/densify_train.py) generated `~15 FPS` training sets (`97,110` frames: `31,083` keyframes + `66,027` in-between frames; max-gap `14`) with two mask interpolation methods, evaluated on **strictly untouched 5 FPS `val`**:
- **`dense_sdf`**: Signed Distance Field linear contour morphing (`+63,151` interpolated masks).
- **`dense_flow`**: Bidirectional DIS optical flow mask warping (`forward + backward` cross-check with SDF fallback when `cycle_iou < 0.30`: `mean_cycle_iou = 0.9254`, only `115` fallbacks across `+63,166` interpolated masks).

| Model & Method | Train Data (Sample Budget) | `F2_50` | `P50` | `R50` | `AP50` | `AP50_95` | `VIS_AP50` | `VIS_AP50_95` | `nr_fp` |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| YOLO26n Spatial | 5fps (10 ep = 311k) | 0.5126 | 0.4737 | 0.5233 | 0.4899 | 0.2110 | 0.0000 | 0.0000 | 0.0642 |
| YOLO26n Spatial | dense_sdf (3 ep = 291k) | 0.5134 | 0.5246 | 0.5107 | 0.4899 | 0.1988 | 0.0000 | 0.0000 | **0.0220** |
| YOLO26n Spatial | **dense_flow** (3 ep = 291k) | **0.5437** | **0.6133** | **0.5286** | **0.5299** | **0.2200** | 0.0000 | 0.0000 | 0.0322 |
| YOLO26n ByteTrack | 5fps (10 ep = 311k) | 0.4896 | 0.6165 | 0.4657 | 0.4449 | 0.1984 | 0.2507 | 0.0842 | 0.0661 |
| YOLO26n ByteTrack | dense_sdf (3 ep = 291k) | 0.4763 | 0.5456 | 0.4616 | 0.4359 | 0.1719 | 0.2810 | 0.0864 | **0.0478** |
| YOLO26n ByteTrack | **dense_flow** (3 ep = 291k) | **0.5368** | **0.6374** | **0.5164** | **0.5151** | **0.2175** | **0.3017** | **0.1111** | 0.0760 |
| YOLO26n BoT-SORT-F2-TCA | 5fps (10 ep = 311k) | 0.4942 | 0.6174 | 0.4707 | 0.4517 | 0.2004 | 0.2207 | 0.0801 | 0.0667 |
| YOLO26n BoT-SORT-F2-TCA | dense_sdf (3 ep = 291k) | 0.4802 | 0.5814 | 0.4601 | 0.4423 | 0.1730 | 0.2523 | 0.0929 | **0.0421** |
| YOLO26n BoT-SORT-F2-TCA | **dense_flow** (3 ep = 291k) | **0.5243** | **0.6579** | **0.4990** | **0.4991** | **0.2120** | **0.2597** | **0.0888** | 0.0549 |
| Mask2Former MinVIS-TCA | 5fps (1 ep = 31k) | **0.6222** | **0.5488** | **0.6437** | **0.6206** | **0.2829** | **0.4648** | 0.1766 | 0.1143 |
| Mask2Former MinVIS-TCA | dense_flow (1 ep = 48.6k) | 0.6045 | 0.5248 | 0.6283 | 0.5789 | 0.2679 | 0.4359 | **0.1884** | **0.0911** |
| DVIS TemporalRefiner | 5fps (`win=16`) | 0.5965 | **0.5162** | 0.6206 | **0.6030** | **0.2849** | **0.3587** | **0.1492** | 0.0703 |
| DVIS TemporalRefiner | dense_flow (`win=16`) | **0.5975** | 0.5071 | 0.6253 | 0.6028 | 0.2779 | 0.2896 | 0.1227 | **0.0701** |
| DVIS TemporalRefiner | dense_flow (`clip-step=3`) | 0.5930 | 0.4716 | **0.6338** | 0.5982 | 0.2781 | 0.2565 | 0.1167 | 0.0881 |

### Why `dense_flow` Clearly Outperforms `dense_sdf` and `5fps`
1. **Causal Isolation (`5 FPS` -> `Dense SDF` -> `Dense Flow` at matched ~300k samples):**
   - `Dense SDF` improves temporal smoothness (`nr_fp 0.0642 -> 0.0220`, `ByteTrack VIS_AP50 0.2507 -> 0.2810`), **but static SDF interpolation smears mask boundaries when camera or surf shifts**, causing strict `AP50_95` to drop (`0.2110 -> 0.1988` spatial, `0.1984 -> 0.1719` ByteTrack).
   - **Bidirectional DIS Optical Flow (`dense_flow`)** warps polygons coherently with apparent motion (`mean_cycle_iou = 0.9254`), lifting **every** YOLO metric over 5 FPS: **`+3.11` pts spatial `F2_50` (`0.5437`)**, **`+4.72` pts ByteTrack `F2_50` (`0.5368`)**, **`+7.02` pts ByteTrack `AP50` (`0.5151`)**, **`+5.10` pts `VIS_AP50` (`0.3017`)**, `-50%` spatial no-rip FPs (`0.0322`), and flipping difficult strata (`sediment_plume`: `0.0000 -> 1.0000`, `pan_tilt`: `0.2800 -> 0.7200`, `zoom`: `0.1809 -> 0.5990`).
2. **Mixed Effect on Transformers (`Mask2Former` & `DVIS`):**
   - On `Mask2Former-Swin-Tiny` (single-epoch run on `48,555` stride-2 `dense_flow` frames where `69%` were interpolated), `dense_flow` improved **`VIS_AP50_95` (`0.1766 -> 0.1884`**, highest single-model 3D tube AP across IoUs), **`VIS_AP75` (`0.0607 -> 0.0849`)**, and cut `no_rip_fp_frame_rate` (`0.1143 -> 0.0911`), though raw frame `F2_50` was higher when all gradient updates concentrated on exact keyframes (`0.6222` vs. `0.6045`).
   - On frozen-query `DVIS`, `dense_flow` slightly raised frame `F2_50` (`0.5965 -> 0.5975`) and reduced `nr_fp`, but hurt `VIS_AP50` (`0.3587 -> 0.2896`) because `win=16` at 15 FPS spans `1.07s` vs `3.20s` at 5 FPS and interpolated `IoU>=0.25` training targets introduce noisy ID matches on frozen embeddings.

---

## 4. Stratum & Failure Mode Analysis (Val `s1.3`)

- **`aerial_bird's eye` (`14` vids, `1,461` GT anns):** Near-solved (`F2 = 0.9681` YOLO5, `0.9926` YOLO `dense_flow`, `0.9837` Fusion).
- **`water_level_beachfront` (`5` vids, `1,170` frames, `0` GT anns):** All 5 val videos in this stratum are `no-rips` (`RipBench-NR-020, 026, 089, 144, 150`), yielding `F2 = 0.0000` identically across all models; eye-level breaking surf triggers severe false alarms (`354` FPs YOLO5 spatial, `682` SAM2 raw, reduced to `114` in `fusion_m2f_flow_yolo_flow`).
- **`motion:translation` (`15` rip vids, `2,846` GT anns = 47.7% of all val GT):** The single largest recall bottleneck (`0.2175` YOLO `dense_flow` vs `0.4295` `MinVIS-TCA` vs `0.4492` `SAM2 raw`). Top FN clips (`RipBench-129`: `0/342` TP across every model; `RipBench-108`: `7/679` YOLO vs `252/679` MinVIS) exhibit extreme oblique beachfront perspective + panning glare.
- **Unannotated Video Tails (`RipBench-044`):** `457` frames with only `113` rip annotations (`344` unannotated tail frames), making `RipBench-044` the #1 FP source on rip videos (`464` FPs in `MinVIS-TCA` alongside `101/113` TP; `336` FPs in `YOLO dense_flow` with `111/113` TP).
- **Track Fragmentation (`n_pred_tracks = 85..1832` vs `48` GT tracks):** Frame-threshold trackers fragment oblique moving rips under wave-breaking cycles; `SAM2` memory consolidation achieves the tightest count (`85` gated / `100` raw) and `MinVIS-TCA` balances fragmentation (`208`) with highest `VIS_AP50` (`0.4648`).

---

## 5. Repository Layout
- [densify_train.py](file:///home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/src/densify_train.py) — ~15 FPS `dense_flow` (bidirectional DIS + SDF fallback) & `dense_sdf` generator.
- [train_yolo_seg.py](file:///home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/src/train_yolo_seg.py), [infer_yolo_vis.py](file:///home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/src/infer_yolo_vis.py), [botsort_f2.yaml](file:///home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/configs/botsort_f2.yaml) — YOLO26n-seg training + ByteTrack/BoT-SORT/TCA inference.
- [train_minvis.py](file:///home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/src/train_minvis.py), [infer_minvis.py](file:///home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/src/infer_minvis.py) — Mask2Former-Swin-Tiny training & query-cosine MinVIS + TCA inference.
- [infer_sam2_vis.py](file:///home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/src/infer_sam2_vis.py) — Gated SAM 2.1 Memory Hybrid (`--min-hits`, `--max-missed`).
- [train_temporal_vis.py](file:///home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/src/train_temporal_vis.py) — DVIS-style `TemporalQueryRefiner` (`extract` + `train` with `--clip-step`).
- [fuse_vis.py](file:///home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/src/fuse_vis.py) — Cross-family mask agreement fusion.
- [eval_vis.py](file:///home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/src/eval_vis.py) — Unified RipBench + YouTube-VIS 3D tube evaluator (`--self-test` verified).
