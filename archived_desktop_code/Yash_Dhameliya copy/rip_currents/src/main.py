"""CLI.  Every Config field is a flag, and every invocation writes to its own runs/ folder.

    python src/main.py train      --steps 2000 --rank 32 --lr 1e-4
    python src/main.py test       --lora_path runs/train_.../lora --num_samples 20
    python src/main.py train_test --run_name first_try
"""

import argparse
import gc
from pathlib import Path

import config
from runs import Run, newest_adapter


def free_gpu() -> None:
    import torch
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=["train", "test", "train_test"])
    config.add_args(parser)
    args = parser.parse_args()
    cfg = config.from_args(args)

    run = Run(cfg, args.mode)
    run.log(f"[run] {args.mode} -> {run.path}")

    lora_dir = None
    if args.mode in ("train", "train_test"):
        from train import train
        lora_dir = train(cfg, run)
        free_gpu()

    if args.mode in ("test", "train_test"):
        if lora_dir is None and cfg.use_lora:
            lora_dir = Path(cfg.lora_path) if cfg.lora_path else newest_adapter(cfg.runs_dir)
            if lora_dir is None:
                raise SystemExit("no adapter found: pass --lora_path, run train first, or use --no-use_lora")
        from generate import run_test
        run_test(cfg, run, lora_dir)


if __name__ == "__main__":
    main()
