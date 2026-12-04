"""File exporters. Both write to a temporary file and rename it into place on
close, so a crashed run never leaves a half-written file where a downstream
job expects a complete one."""

from __future__ import annotations

import csv
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import IO, Any


class _AtomicFile:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._tmp = self.path.with_name(self.path.name + ".partial")
        self.handle: IO[str] = self._tmp.open("w", encoding="utf-8", newline="")

    def close(self) -> None:
        self.handle.close()
        os.replace(self._tmp, self.path)

    def abort(self) -> None:
        self.handle.close()
        self._tmp.unlink(missing_ok=True)


class JsonlExporter:
    """One JSON object per line. `path=None` writes to stdout."""

    def __init__(self, path: str | Path | None) -> None:
        self._file = _AtomicFile(path) if path is not None else None
        self._out = self._file.handle if self._file else sys.stdout
        self.count = 0

    def write(self, key: str, item: dict[str, Any]) -> None:
        self._out.write(json.dumps(item, ensure_ascii=False) + "\n")
        self.count += 1

    def close(self) -> None:
        if self._file:
            self._file.close()
        else:
            self._out.flush()

    def abort(self) -> None:
        if self._file:
            self._file.abort()


class CsvExporter:
    """CSV with one column per schema field. Nested values are JSON-encoded."""

    def __init__(self, path: str | Path, fieldnames: Sequence[str]) -> None:
        self._file = _AtomicFile(path)
        self._writer = csv.DictWriter(self._file.handle, fieldnames=list(fieldnames))
        self._writer.writeheader()
        self.count = 0

    def write(self, key: str, item: dict[str, Any]) -> None:
        row = {
            name: json.dumps(value) if isinstance(value, (dict, list)) else value
            for name, value in item.items()
        }
        self._writer.writerow(row)
        self.count += 1

    def close(self) -> None:
        self._file.close()

    def abort(self) -> None:
        self._file.abort()
