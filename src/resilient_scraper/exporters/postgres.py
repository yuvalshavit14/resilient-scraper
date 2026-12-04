"""Postgres exporter (install with the `postgres` extra).

Items are upserted into a single JSONB table keyed by (site, key), so the
table always holds the latest version of every item. Everything runs in one
transaction, committed on close.
"""

from __future__ import annotations

import json
import re
from typing import Any

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


class PostgresExporter:
    def __init__(
        self, conn: Any, *, site: str, table: str = "scraped_items", batch_size: int = 500
    ) -> None:
        if not _IDENTIFIER.match(table):
            raise ValueError(f"invalid table name: {table!r}")
        self._conn = conn
        self._site = site
        self._batch_size = batch_size
        self._rows: list[tuple[str, str, str]] = []
        self.count = 0
        self._upsert = (
            f'INSERT INTO "{table}" (site, key, data) VALUES (%s, %s, %s::jsonb) '
            "ON CONFLICT (site, key) DO UPDATE SET data = EXCLUDED.data, last_seen = now()"
        )
        with conn.cursor() as cur:
            cur.execute(
                f'CREATE TABLE IF NOT EXISTS "{table}" ('
                "site text NOT NULL, key text NOT NULL, data jsonb NOT NULL, "
                "first_seen timestamptz NOT NULL DEFAULT now(), "
                "last_seen timestamptz NOT NULL DEFAULT now(), "
                "PRIMARY KEY (site, key))"
            )

    @classmethod
    def connect(cls, dsn: str, *, site: str, **kwargs: Any) -> PostgresExporter:
        try:
            import psycopg
        except ImportError:
            raise RuntimeError(
                "Postgres export needs the extra: pip install 'resilient-scraper[postgres]'"
            ) from None
        return cls(psycopg.connect(dsn), site=site, **kwargs)

    def write(self, key: str, item: dict[str, Any]) -> None:
        self._rows.append((self._site, key, json.dumps(item, ensure_ascii=False)))
        self.count += 1
        if len(self._rows) >= self._batch_size:
            self._flush()

    def _flush(self) -> None:
        if not self._rows:
            return
        with self._conn.cursor() as cur:
            cur.executemany(self._upsert, self._rows)
        self._rows.clear()

    def close(self) -> None:
        try:
            self._flush()
            self._conn.commit()
        finally:
            self._conn.close()

    def abort(self) -> None:
        try:
            self._conn.rollback()
        finally:
            self._conn.close()
