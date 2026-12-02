#!/usr/bin/env bash
# Run the SDXL swimmer pipeline in order: build dataset -> train LoRA -> generate.
#
#   ./run_pipeline.sh all          # all three stages
#   ./run_pipeline.sh build        # 1. build the 1024 px training canvases
#   ./run_pipeline.sh train        # 2. train a fresh LoRA on the newest dataset
#   ./run_pipeline.sh generate     # 3. generate with the newest LoRA (+ a no-LoRA baseline)
#   ./run_pipeline.sh compare      # early vs middle vs late checkpoint, same frames and seeds
#   ./run_pipeline.sh refine       # best LoRA + second water pass over hips and legs
#
# Bigger swimmers, submerged-only training (rebuild + retrain + generate):
#   SWIMMER_LENGTH=150 ONLY_PARTIAL=1 ./run_pipeline.sh all
#
# With viewpoint labels from label_viewpoints.py (generation then asks for
# "nadir drone photo" automatically):
#   VIEWPOINTS=viewpoints.json ONLY_PARTIAL=1 ./run_pipeline.sh build
#   VIEWPOINTS=viewpoints.json ONLY_PARTIAL=1 ONLY_OVERHEAD=1 ./run_pipeline.sh build   # drop ground shots
#
# Settings can be overridden from the shell, for example:
#   STEPS=1200 CANDIDATES=40 ./run_pipeline.sh all
#   VIEWPOINTS=dataset_audits/viewpoints.json ./run_pipeline.sh build
#
# Run it from the rip_currents folder (the one that contains src/ and models/).
set -euo pipefail

cd "$(dirname "$0")"
# Use $PYTHON if set, else the active environment's python, else python3.
if [[ -z "${PYTHON:-}" ]]; then
    if command -v python >/dev/null 2>&1; then PYTHON=python; else PYTHON=python3; fi
fi
"$PYTHON" -c "import torch, diffusers, ultralytics" 2>/dev/null || {
    echo "$PYTHON cannot import torch/diffusers/ultralytics." >&2
    echo "Activate the environment you train with (e.g. 'conda activate <env>' or" >&2
    echo "'source <venv>/bin/activate'), or run: PYTHON=/path/to/python $0 ${1:-all}" >&2
    exit 1
}
echo "Using $("$PYTHON" -c 'import sys; print(sys.executable)')"
STAMP="$(date +%Y%m%d_%H%M%S)"

DATASET_ROOT="${DATASET_ROOT:-dataset_sources}"
MODEL_ROOT="${MODEL_ROOT:-trained_models}"
OUTPUT_ROOT="${OUTPUT_ROOT:-runs}"

# Optional JSON {photo file name: "nadir drone photo" | "oblique aerial photo" | "photo"}.
VIEWPOINTS="${VIEWPOINTS:-}"
# Optional JSON {photo file name: "wearing a life jacket" | "in swimwear"}.
ATTIRE_OVERRIDES="${ATTIRE_OVERRIDES:-}"
VARIANTS="${VARIANTS:-2}"
ONLY_PARTIAL="${ONLY_PARTIAL:-0}"  # 1 = train only on photos annotated as partly submerged
ONLY_OVERHEAD="${ONLY_OVERHEAD:-0}"  # 1 = drop photos labelled ground-level in $VIEWPOINTS

# Swimmer length in RipVIS pixels. Used for generation AND, at +-15%, for the
# drone scale of the training canvases, so both stay matched. Change it, then
# rebuild and retrain for best results.
SWIMMER_LENGTH="${SWIMMER_LENGTH:-130}"
DRONE_MIN="$(awk -v s="$SWIMMER_LENGTH" 'BEGIN { printf "%.0f", s * 0.85 }')"
DRONE_MAX="$(awk -v s="$SWIMMER_LENGTH" 'BEGIN { printf "%.0f", s * 1.15 }')"
DEVICE="${DEVICE:-cpu}"            # YOLO device for dataset building; "0" for the first GPU

STEPS="${STEPS:-1500}"
RANK="${RANK:-16}"
LR="${LR:-1e-4}"
EVAL_EVERY="${EVAL_EVERY:-100}"

CANDIDATES="${CANDIDATES:-20}"
FRAME_STRIDE="${FRAME_STRIDE:-2}"
# View label for generation prompts. Empty = taken from the trained model's
# captions: "nadir drone photo" if it was trained with viewpoint labels, else "photo".
VIEW="${VIEW:-}"
LORA_SCALE="${LORA_SCALE:-1.0}"
SEED="${SEED:-12007}"

resolve_view() {  # resolve_view MODEL_DIR
    [[ -n "$VIEW" ]] && return
    if grep -q '"nadir drone photo of' "$1/config.json" 2>/dev/null; then
        VIEW="nadir drone photo"
    else
        VIEW="photo"
    fi
    echo "Prompt view label: $VIEW"
}

newest() {  # newest directory matching a glob, or nothing
    ls -dt $1 2>/dev/null | head -n 1 || true
}

build() {
    local out="$DATASET_ROOT/desktop277_canvases_$STAMP"
    local extra=()
    [[ -n "$VIEWPOINTS" ]] && extra+=(--viewpoints "$VIEWPOINTS")
    [[ -n "$ATTIRE_OVERRIDES" ]] && extra+=(--attire-overrides "$ATTIRE_OVERRIDES")
    [[ "$ONLY_PARTIAL" == 1 ]] && extra+=(--only-partial)
    if [[ "$ONLY_OVERHEAD" == 1 ]]; then
        [[ -z "$VIEWPOINTS" ]] && { echo "ONLY_OVERHEAD=1 needs VIEWPOINTS=viewpoints.json" >&2; exit 1; }
        extra+=(--only-view "nadir drone photo")
    fi
    echo "=== 1/3 Building training canvases -> $out"
    echo "    swimmer $DRONE_MIN-$DRONE_MAX px, only partial: $ONLY_PARTIAL, only overhead: $ONLY_OVERHEAD, viewpoints: ${VIEWPOINTS:-none}"
    "$PYTHON" src/build_desktop277_pairs.py --output "$out" \
        --variants "$VARIANTS" --device "$DEVICE" \
        --drone-length "$DRONE_MIN" "$DRONE_MAX" ${extra[@]+"${extra[@]}"}
    echo "Review $out/previews/pairs_*.jpg (arrows must point to the feet) and $out/summary.json"
}

train() {
    local data
    data="$(newest "$DATASET_ROOT/desktop277_canvases_*")"
    [[ -z "$data" ]] && { echo "No dataset found; run the build stage first." >&2; exit 1; }
    local out="$MODEL_ROOT/sdxl_desktop277_canvases_$STAMP"
    echo "=== 2/3 Training a fresh LoRA on $data -> $out"
    "$PYTHON" src/train_real_inpaint_lora.py \
        --manifest "$data/manifest.json" \
        --decisions "$data/decisions.json" \
        --captions "$data/captions.json" \
        --output "$out" \
        --steps "$STEPS" --rank "$RANK" --lr "$LR" \
        --image-size 1024 --eval-every "$EVAL_EVERY"
    echo "Best adapter: $out/lora   (all checkpoints: $out/checkpoints/)"
}

generate() {
    local model
    model="$(newest "$MODEL_ROOT/sdxl_desktop277_canvases_*")"
    [[ -z "$model" || ! -f "$model/lora/pytorch_lora_weights.safetensors" ]] && {
        echo "No trained LoRA found; run the train stage first." >&2; exit 1; }
    resolve_view "$model"
    local common=(--lora-path "$model/lora" --candidates "$CANDIDATES"
                  --frame-stride "$FRAME_STRIDE" --view "$VIEW" --seed "$SEED" --swimmer-length "$SWIMMER_LENGTH")
    local out="$OUTPUT_ROOT/sdxl_generate_$STAMP"
    echo "=== 3/3 Generating with $model/lora (scale $LORA_SCALE) -> $out"
    "$PYTHON" src/sdxl_native_inpaint_smoke.py "${common[@]}" \
        --output "$out" --lora-scale "$LORA_SCALE"
    # Same frames, masks and seeds without the LoRA, so you can see what it adds.
    echo "=== Baseline without LoRA -> ${out}_no_lora"
    "$PYTHON" src/sdxl_native_inpaint_smoke.py "${common[@]}" \
        --output "${out}_no_lora" --lora-scale 0.0
    echo "Compare $out/native_inpaint_outputs/ with ${out}_no_lora/native_inpaint_outputs/"
}

newest_model() {
    local model
    model="$(newest "$MODEL_ROOT/sdxl_desktop277_canvases_*")"
    [[ -z "$model" || ! -f "$model/lora/pytorch_lora_weights.safetensors" ]] && {
        echo "No trained LoRA found; run the train stage first." >&2; exit 1; }
    echo "$model"
}

# side_by_side OUT_JPG LABEL1 DIR1 LABEL2 DIR2 ...
# One row per candidate, one column per folder of candidate_XX.jpg images.
side_by_side() {
    "$PYTHON" - "$@" <<'PY'
import sys
from pathlib import Path
import cv2
import numpy as np

out, pairs = Path(sys.argv[1]), sys.argv[2:]
columns = [(pairs[i], Path(pairs[i + 1])) for i in range(0, len(pairs), 2)]
names = sorted({p.name for _, d in columns for p in d.glob("candidate_*.jpg")})
tile, rows = 320, []
header = np.full((36, tile * len(columns), 3), 30, np.uint8)
for c, (label, _) in enumerate(columns):
    cv2.putText(header, label, (c * tile + 8, 25), cv2.FONT_HERSHEY_SIMPLEX, .7,
                (255, 255, 255), 2, cv2.LINE_AA)
for name in names:
    row = []
    for _, folder in columns:
        image = cv2.imread(str(folder / name))
        row.append(np.zeros((tile, tile, 3), np.uint8) if image is None
                   else cv2.resize(image, (tile, tile), interpolation=cv2.INTER_AREA))
    rows.append(np.hstack(row))
if rows:
    cv2.imwrite(str(out), np.vstack([header] + rows), [cv2.IMWRITE_JPEG_QUALITY, 90])
    print(f"Side-by-side sheet: {out}")
PY
}

compare() {
    # Same frames, masks and seeds for an early, middle and late checkpoint.
    # Override with e.g. CKPTS="000300 000800 001500" ./run_pipeline.sh compare
    local model
    model="$(newest_model)"
    resolve_view "$model"
    local available=()
    mapfile -t available < <(ls -d "$model"/checkpoints/step_* 2>/dev/null | sort | xargs -n1 basename)
    [[ ${#available[@]} -eq 0 ]] && { echo "No checkpoints in $model/checkpoints" >&2; exit 1; }
    local chosen=()
    if [[ -n "${CKPTS:-}" ]]; then
        for step in $CKPTS; do chosen+=("step_$step"); done
    else
        local n=${#available[@]}
        chosen=("${available[0]}" "${available[$((n / 2))]}" "${available[$((n - 1))]}")
        mapfile -t chosen < <(printf '%s\n' "${chosen[@]}" | awk '!seen[$0]++')
    fi
    local out="$OUTPUT_ROOT/compare_$STAMP"
    local sheet_args=("$out/checkpoints.jpg")
    mkdir -p "$out"
    for ckpt in "${chosen[@]}"; do
        [[ -f "$model/checkpoints/$ckpt/pytorch_lora_weights.safetensors" ]] || {
            echo "Skipping $ckpt (not found; available: ${available[*]})" >&2; continue; }
        echo "=== Checkpoint $ckpt -> $out/$ckpt"
        "$PYTHON" src/sdxl_native_inpaint_smoke.py --lora-path "$model/checkpoints/$ckpt" \
            --output "$out/$ckpt" --candidates "${COMPARE_CANDIDATES:-12}" \
            --frame-stride "${COMPARE_STRIDE:-3}" --view "$VIEW" --seed "$SEED" --swimmer-length "$SWIMMER_LENGTH" \
            --lora-scale "$LORA_SCALE"
        sheet_args+=("$ckpt" "$out/$ckpt/native_inpaint_outputs")
    done
    side_by_side "${sheet_args[@]}"
    echo "Look for legs getting dimmer/greener (more submerged) from left to right."
}

refine() {
    # Best LoRA with the second water pass over hips and legs.
    local model
    model="$(newest_model)"
    resolve_view "$model"
    local out="$OUTPUT_ROOT/refine_$STAMP"
    echo "=== Water pass with $model/lora -> $out"
    "$PYTHON" src/sdxl_native_inpaint_smoke.py --lora-path "$model/lora" \
        --output "$out" --candidates "$CANDIDATES" --frame-stride "$FRAME_STRIDE" \
        --view "$VIEW" --seed "$SEED" --swimmer-length "$SWIMMER_LENGTH" --lora-scale "$LORA_SCALE" \
        --surface-refine --protect-generated-face --anatomy-aware-water-mask \
        --surface-refine-strength "${REFINE_STRENGTH:-0.5}"
    side_by_side "$out/before_after.jpg" "first pass" "$out/native_inpaint_outputs" \
        "with water pass" "$out/surface_refine_outputs"
}

case "${1:-all}" in
    build) build ;;
    train) train ;;
    generate) generate ;;
    compare) compare ;;
    refine) refine ;;
    all) build; train; generate ;;
    *) echo "usage: $0 [all|build|train|generate|compare|refine]" >&2; exit 2 ;;
esac