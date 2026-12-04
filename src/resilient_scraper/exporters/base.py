from __future__ import annotations

from typing import Any, Protocol


class Exporter(Protocol):
    def write(self, key: str, item: dict[str, Any]) -> None: ...

    def close(self) -> None:
        """Finish the export. Output becomes visible only after this succeeds."""

    def abort(self) -> None:
        """Discard everything written so far."""
