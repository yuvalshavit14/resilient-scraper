"""Exporters write validated items somewhere. Pick one by output target."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from resilient_scraper.exporters.base import Exporter
from resilient_scraper.exporters.files import CsvExporter, JsonlExporter

__all__ = ["CsvExporter", "Exporter", "JsonlExporter", "open_exporter"]


def open_exporter(target: str, *, site: str, fieldnames: Sequence[str]) -> Exporter:
    """Choose an exporter from the --out value.

    `out.jsonl` / `out.ndjson` / `-` (stdout) -> JSON Lines, `out.csv` -> CSV,
    `postgresql://...` -> Postgres (needs the `postgres` extra).
    """
    if target.startswith(("postgres://", "postgresql://")):
        from resilient_scraper.exporters.postgres import PostgresExporter

        return PostgresExporter.connect(target, site=site)
    if target == "-":
        return JsonlExporter(None)
    suffix = Path(target).suffix.lower()
    if suffix in (".jsonl", ".ndjson"):
        return JsonlExporter(target)
    if suffix == ".csv":
        return CsvExporter(target, fieldnames)
    raise ValueError(
        f"can't tell output format from {target!r}; use .jsonl, .csv or a postgres URL"
    )
