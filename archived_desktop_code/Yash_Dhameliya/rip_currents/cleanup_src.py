"""Archive Python files in src/ that the current SDXL pipeline does not use.

Starting from the three pipeline scripts, this follows every import (including
imports inside functions) to find all src/ modules they need. Every other .py
file in src/ is listed and, with --apply, moved into src/_archive_<timestamp>/.
Nothing is deleted, so an archived file can be moved back if an old pipeline
still needs it. Non-Python files and folders (models, data, etc.) are left alone.

    python cleanup_src.py            # dry run: show what would be archived
    python cleanup_src.py --apply    # move the unused files
"""

from __future__ import annotations

import argparse
import ast
import shutil
import sys
from datetime import datetime
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
ENTRY_SCRIPTS = ("build_desktop277_pairs.py", "train_real_inpaint_lora.py",
                 "sdxl_native_inpaint_smoke.py")


def imported_names(path: Path) -> set[str]:
    """Top-level module names imported anywhere in a file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def local_file(name: str) -> Path | None:
    """The src/ file or package for a module name, if it is local."""
    for candidate in (SRC / f"{name}.py", SRC / name / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def required_files() -> set[Path]:
    missing = [name for name in ENTRY_SCRIPTS if not (SRC / name).is_file()]
    if missing:
        sys.exit(f"missing pipeline scripts in {SRC}: {missing}")
    required, queue = set(), [SRC / name for name in ENTRY_SCRIPTS]
    while queue:
        path = queue.pop()
        if path in required:
            continue
        required.add(path)
        for name in imported_names(path):
            dependency = local_file(name)
            if dependency is not None:
                # A local package keeps all of its files.
                if dependency.name == "__init__.py":
                    required.update(dependency.parent.rglob("*.py"))
                queue.append(dependency)
    return required


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="move the unused files")
    parser.add_argument("--keep", nargs="*", default=[],
                        help="extra src/ file names to keep even if not imported")
    args = parser.parse_args()

    required = required_files() | {SRC / name for name in args.keep}
    candidates = sorted(path for path in SRC.glob("*.py") if path not in required)

    print(f"Keeping {len(required)} file(s) used by the pipeline:")
    for path in sorted(required):
        print(f"  keep     {path.relative_to(SRC)}")
    if not candidates:
        print("\nNothing to archive.")
        return
    print(f"\n{'Archiving' if args.apply else 'Would archive'} {len(candidates)} unused file(s):")
    for path in candidates:
        print(f"  archive  {path.name}")
    if not args.apply:
        print("\nDry run only. Re-run with --apply to move them.")
        return

    archive = SRC / f"_archive_{datetime.now():%Y%m%d_%H%M%S}"
    archive.mkdir()
    for path in candidates:
        shutil.move(str(path), str(archive / path.name))
    pycache = SRC / "__pycache__"
    if pycache.is_dir():
        shutil.rmtree(pycache)          # regenerated automatically on the next run
    print(f"\nMoved to {archive}. Move a file back if an old pipeline still needs it.")


if __name__ == "__main__":
    main()