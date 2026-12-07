"""The audio spool: a tmpfs directory shared by the api (writer) and the worker (reader).

It must be a RAM-backed mount (Docker tmpfs volume with `noswap`): raw audio never reaches a disk.
Layout: <spool>/<device_id>/<boot_id>/<seq:08d>.bin + .json. The .json is renamed into place last,
so its presence means the chunk is complete.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(frozen=True)
class ChunkMeta:
    device_id: str
    boot_id: str
    seq: int
    recording_id: int
    codec: str
    sample_rate: int
    n_samples: int
    n_bytes: int
    start_ms: int  # wall-clock time of the first sample (resolved by the api)
    received_ms: int
    final: bool = False

    @property
    def duration_ms(self) -> int:
        return round(self.n_samples * 1000 / self.sample_rate)

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.duration_ms


class Spool:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _dir(self, device_id: str, boot_id: str) -> Path:
        if not ID_RE.match(device_id) or not ID_RE.match(boot_id):
            raise ValueError("invalid device or boot id")
        return self.root / device_id / boot_id

    def _base(self, device_id: str, boot_id: str, seq: int) -> Path:
        return self._dir(device_id, boot_id) / f"{seq:08d}"

    def exists(self, device_id: str, boot_id: str, seq: int) -> bool:
        return self._base(device_id, boot_id, seq).with_suffix(".json").exists()

    def write(self, meta: ChunkMeta, body: bytes) -> None:
        base = self._base(meta.device_id, meta.boot_id, meta.seq)
        base.parent.mkdir(parents=True, exist_ok=True)
        bin_tmp = base.with_suffix(".bin.tmp")
        json_tmp = base.with_suffix(".json.tmp")
        bin_tmp.write_bytes(body)
        os.replace(bin_tmp, base.with_suffix(".bin"))
        json_tmp.write_text(json.dumps(asdict(meta)), encoding="utf-8")
        os.replace(json_tmp, base.with_suffix(".json"))

    def streams(self) -> dict[tuple[str, str], list[ChunkMeta]]:
        """All complete chunks, grouped per (device, boot) and sorted by seq."""
        out: dict[tuple[str, str], list[ChunkMeta]] = {}
        if not self.root.exists():
            return out
        for meta_file in self.root.glob("*/*/*.json"):
            try:
                meta = ChunkMeta(**json.loads(meta_file.read_text(encoding="utf-8")))
            except (OSError, ValueError, TypeError):
                continue  # half-written or removed meanwhile
            out.setdefault((meta.device_id, meta.boot_id), []).append(meta)
        for metas in out.values():
            metas.sort(key=lambda m: m.seq)
        return out

    def read(self, meta: ChunkMeta) -> bytes:
        return self._base(meta.device_id, meta.boot_id, meta.seq).with_suffix(".bin").read_bytes()

    def delete(self, metas: list[ChunkMeta]) -> None:
        dirs = set()
        for meta in metas:
            base = self._base(meta.device_id, meta.boot_id, meta.seq)
            for suffix in (".json", ".bin"):
                base.with_suffix(suffix).unlink(missing_ok=True)
            dirs.add(base.parent)
        for d in dirs:
            for parent in (d, d.parent):
                try:
                    parent.rmdir()  # only succeeds when empty
                except OSError:
                    break

    def total_bytes(self) -> int:
        if not self.root.exists():
            return 0
        return sum(p.stat().st_size for p in self.root.glob("*/*/*.bin"))
