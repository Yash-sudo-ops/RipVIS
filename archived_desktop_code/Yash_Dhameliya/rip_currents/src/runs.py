"""Run tracking: every invocation gets a fresh, uniquely named folder under runs/."""

import dataclasses
import json
import sys
import time
from pathlib import Path

from config import Config


class Run:
    def __init__(self, cfg: Config, mode: str) -> None:
        self._json_cache: dict[str, object] = {}
        stamp = time.strftime("%Y%m%d-%H%M%S")
        name = f"{mode}_{stamp}" + (f"_{cfg.run_name}" if cfg.run_name else "")
        cfg.runs_dir.mkdir(parents=True, exist_ok=True)
        path, n = cfg.runs_dir / name, 1
        while True:                       # mkdir is atomic, so two runs can never share a folder
            try:
                path.mkdir()
                break
            except FileExistsError:
                n += 1
                path = cfg.runs_dir / f"{name}_{n}"
        self.path = path
        self.save_json("config.json", {"mode": mode, "argv": sys.argv, **dataclasses.asdict(cfg)})

    def _ensure(self) -> None:
        """Recreate transient run storage if a workspace cleanup removes it mid-job."""
        if self.path.is_dir():
            return
        self.path.mkdir(parents=True, exist_ok=True)
        for name, obj in self._json_cache.items():
            (self.path / name).write_text(json.dumps(obj, indent=2, default=str))

    def subdir(self, name: str) -> Path:
        self._ensure()
        d = self.path / name
        d.mkdir(parents=True, exist_ok=True)
        return d

    def save_json(self, name: str, obj) -> None:
        self._json_cache[name] = obj
        self._ensure()
        (self.path / name).write_text(json.dumps(obj, indent=2, default=str))

    def log(self, msg: str) -> None:
        print(msg, flush=True)
        self._ensure()
        with open(self.path / "log.txt", "a") as f:
            f.write(msg + "\n")


def newest_adapter(runs_dir: Path) -> Path | None:
    """Adapter folder of the most recent run that saved one."""
    found = sorted(runs_dir.glob("*/lora/pytorch_lora_weights.safetensors"),
                   key=lambda p: p.stat().st_mtime)
    return found[-1].parent if found else None
