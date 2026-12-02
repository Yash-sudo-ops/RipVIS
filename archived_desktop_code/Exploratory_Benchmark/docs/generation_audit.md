# SeaDronesSee generation audit

This audit records facts read from the source files on 2026-09-29. Directory names were not treated as provenance.

- `instances_train.json` contains 8,930 images and 57,760 boxes; 37,096 boxes have category ID 1, whose category name is `swimmer`.
- `instances_val.json` contains 1,547 images and 9,630 boxes; 6,206 boxes are swimmers.
- Neither COCO file contains segmentation masks or pose labels. A bounding box must never be used as a body mask.
- `seadrone_manifest.json` contains 500 training-crop records. All resolve to swimmer annotations from the COCO train file. Four crop files are missing, leaving 496 readable crops from 216 images and four source videos.
- The original `lora_swimmer_seadrone_v2` split used image-ID gaps. Reproducing that code yields 440 train and 56 validation crops, matching its metadata, but `NorthSea_Fri_DJI_0112.MP4` and `NorthSea_Sat_DJI_0126.MP4` occur on both sides. Its validation loss is therefore not sequence-independent.
- The v2 checkpoint metadata declares SDXL inpainting, `data=seadrone`, rank 16, alpha 8, 440 train crops, and 56 validation crops. Every checkpoint file contains 1,444 tensors forming 722 A/B LoRA module pairs. Step 1250 has the lowest recorded validation MSE, 0.02392.
- The v2 trainer assigned one pose caption to every crop and used a synthetic ellipse instead of a person mask. The corresponding inference path also used an ellipse. This weak spatial supervision is the primary cause of upright, hovering, dry, or amorphous people; prompt changes cannot recover missing body geometry.
- The tracked split configuration now groups by authoritative `source.video`: 359 crop-train examples from two videos, 108 crop-validation examples from one video, and 29 crop-test examples from one video.
- The controlled comparison uses `val_crop_14930_3493.png` from official-validation sequence `DJI_0032.MP4`. That sequence is absent from the four-video LoRA crop bank, so neither the image nor an adjacent frame was used to train v2.
- Detector evaluation uses 56 downloaded, annotated full frames from official-validation sequence `DJI_0011_d3.mov`. Generated training manifests must carry their swimmer source sequence, and evaluation aborts on missing provenance or overlap.

The reference-preserving arm keeps the reviewed body-mask pixels from the real SeaDronesSee crop and edits only a separate narrow contact ring. It must be labeled as a composite of a real person. The true generative arm uses the same held-out body geometry, placement, RipVIS frame, and seed, while replacing every body and contact-ring pixel through SDXL inpainting.
