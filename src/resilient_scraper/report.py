from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from resilient_scraper.health import HealthReport


@dataclass
class RunStats:
    pages_fetched: int = 0
    # Fetch failures (after retries), HTTP 4xx/5xx and pages whose parse() raised.
    pages_failed: int = 0
    items_extracted: int = 0
    items_valid: int = 0
    items_invalid: int = 0
    items_new: int = 0
    items_updated: int = 0
    items_unchanged: int = 0
    items_exported: int = 0
    failed_urls: list[str] = field(default_factory=list)


@dataclass
class RunReport:
    site: str
    started_at: datetime
    finished_at: datetime
    stats: RunStats
    health: HealthReport

    @property
    def healthy(self) -> bool:
        return self.health.healthy

    @property
    def duration(self) -> float:
        return (self.finished_at - self.started_at).total_seconds()

    def to_dict(self) -> dict[str, Any]:
        return {
            "site": self.site,
            "healthy": self.healthy,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat(),
            "duration_s": round(self.duration, 2),
            "stats": asdict(self.stats),
            "health": asdict(self.health),
        }

    def summary(self) -> str:
        s = self.stats
        lines = [
            f"{self.site}: {'HEALTHY' if self.healthy else 'UNHEALTHY'} in {self.duration:.1f}s",
            f"  pages  {s.pages_fetched} fetched, {s.pages_failed} failed",
            f"  items  {s.items_extracted} extracted, {s.items_valid} valid, "
            f"{s.items_invalid} invalid",
            f"  dedup  {s.items_new} new, {s.items_updated} updated, "
            f"{s.items_unchanged} unchanged -> {s.items_exported} exported",
        ]
        if self.health.problems:
            lines.append("  problems:")
            lines.extend(f"    - {problem}" for problem in self.health.problems)
        return "\n".join(lines)
