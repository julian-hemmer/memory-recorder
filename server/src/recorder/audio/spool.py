"""RAM-only spool: the audio of each chunk waits here, one file per chunk, until it is transcribed.

`ingest.spool_dir` must be a tmpfs mounted `noswap` (compose.yaml) so that audio never reaches a disk. What the
audio is (codec, start time…) lives in the `chunks` table; the spool only holds the bytes.
"""

from __future__ import annotations

import os
from pathlib import Path


class Spool:
    def __init__(self, root: Path) -> None:
        self.root = root

    def path(self, device_id: str, boot_id: str, seq: int) -> Path:
        """File of a chunk. The ids are validated by the caller: they never contain a path separator or a dot."""
        return self.root / device_id / boot_id / f"{seq:010d}.chunk"

    def used_bytes(self) -> int:
        total = 0
        for directory, _, names in os.walk(self.root):
            for name in names:
                try:
                    total += (Path(directory) / name).stat().st_size
                except FileNotFoundError:  # the worker deleted it meanwhile
                    continue
        return total

    def write(self, path: Path, data: bytes) -> None:
        """Atomic: a reader sees the whole chunk or nothing."""
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        partial = path.with_suffix(".part")
        try:
            partial.write_bytes(data)
            partial.replace(path)
        except OSError:
            partial.unlink(missing_ok=True)
            raise

    def waiting(self) -> dict[tuple[str, str], dict[int, Path]]:
        """Files in the spool: (device, boot) -> seq -> path."""
        files: dict[tuple[str, str], dict[int, Path]] = {}
        for path in self.root.glob("*/*/*.chunk"):
            files.setdefault((path.parts[-3], path.parts[-2]), {})[int(path.stem)] = path
        return files
