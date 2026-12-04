"""Cross-run deduplication backed by SQLite.

Each item is stored as (site, key, content hash). On the next run an item is
"new" if its key was never seen, "updated" if the key exists but the content
changed (a price moved, stock ran out), and "unchanged" otherwise. Only new
and updated items need exporting.

Changes are written in one transaction and committed only after the export
finished, so a crashed run doesn't mark items as seen that never reached the
output.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_items (
    site TEXT NOT NULL,
    key TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    PRIMARY KEY (site, key)
)
"""


class Status(str, Enum):
    NEW = "new"
    UPDATED = "updated"
    UNCHANGED = "unchanged"


class DedupStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path))
        self._conn.execute(SCHEMA)
        self._conn.commit()

    def check(self, site: str, key: str, content_hash: str) -> Status:
        """Classify an item and record it (pending until `commit`)."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        row = self._conn.execute(
            "SELECT content_hash FROM seen_items WHERE site = ? AND key = ?", (site, key)
        ).fetchone()
        if row is None:
            self._conn.execute(
                "INSERT INTO seen_items VALUES (?, ?, ?, ?, ?)", (site, key, content_hash, now, now)
            )
            return Status.NEW
        self._conn.execute(
            "UPDATE seen_items SET content_hash = ?, last_seen = ? WHERE site = ? AND key = ?",
            (content_hash, now, site, key),
        )
        return Status.UNCHANGED if row[0] == content_hash else Status.UPDATED

    def count(self, site: str) -> int:
        (n,) = self._conn.execute(
            "SELECT COUNT(*) FROM seen_items WHERE site = ?", (site,)
        ).fetchone()
        return n

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()
