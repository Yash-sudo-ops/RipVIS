#!/usr/bin/env bash
set -euo pipefail

ROOT="/home/cvl_project_ss26_dumitriu/Desktop/RipVIS/ripbench_vis/data/ripbench"
BASE="https://huggingface.co/datasets/Irikos/RipBench/resolve/main"
mkdir -p "$ROOT"
cd "$ROOT"

if [ ! -d "labels/instance_segmentation" ]; then
  echo "Downloading labels/instance_segmentation.tar.gz (17 MiB)..."
  curl -C - -fL "$BASE/labels/instance_segmentation.tar.gz" -o instance_segmentation.tar.gz
  tar -xzf instance_segmentation.tar.gz
  rm -f instance_segmentation.tar.gz
fi

if [ ! -d "images/sampled_frames/rips" ]; then
  echo "Downloading images/sampled_frames_rips.tar (10.4 GiB)..."
  curl -C - -fL "$BASE/images/sampled_frames_rips.tar" -o sampled_frames_rips.tar
  echo "Extracting sampled_frames_rips.tar..."
  tar -xf sampled_frames_rips.tar
  rm -f sampled_frames_rips.tar
fi

if [ ! -d "images/sampled_frames/no-rips" ]; then
  echo "Downloading images/sampled_frames_no-rips.tar (22.8 GiB)..."
  curl -C - -fL "$BASE/images/sampled_frames_no-rips.tar" -o sampled_frames_no-rips.tar
  echo "Extracting sampled_frames_no-rips.tar..."
  tar -xf sampled_frames_no-rips.tar
  rm -f sampled_frames_no-rips.tar
fi

echo "Done! Current disk usage:"
df -h "$ROOT"
