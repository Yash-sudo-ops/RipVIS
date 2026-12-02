"""List the official MOBDrone video ZIP through HTTP byte ranges only."""

from __future__ import annotations

import zipfile

import fsspec


URL = "https://zenodo.org/records/5996890/files/MOBDrone_videos.zip"


def main() -> None:
    with fsspec.open(URL, "rb", block_size=4 * 1024 * 1024) as remote:
        with zipfile.ZipFile(remote) as archive:
            for item in archive.infolist():
                if not item.is_dir():
                    print(f"{item.file_size:>12} {item.compress_size:>12} {item.filename}")


if __name__ == "__main__":
    main()
