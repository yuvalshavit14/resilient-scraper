"""Crawl a site: fetch pages, parse, validate, dedupe, export, check health."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any

from pydantic import ValidationError

from resilient_scraper.alerts import AlertHook
from resilient_scraper.dedup import DedupStore, Status
from resilient_scraper.exporters import Exporter
from resilient_scraper.fetcher import Fetcher, FetchError
from resilient_scraper.health import HealthMonitor
from resilient_scraper.report import RunReport, RunStats
from resilient_scraper.site import Page, Request, Site, content_hash

log = logging.getLogger(__name__)


def _short_errors(exc: ValidationError, limit: int = 3) -> str:
    parts = []
    for error in exc.errors()[:limit]:
        loc = ".".join(str(p) for p in error["loc"]) or "item"
        parts.append(f"{loc}: {error['msg']}")
    if exc.error_count() > limit:
        parts.append(f"... {exc.error_count() - limit} more")
    return "; ".join(parts)


class Runner:
    def __init__(
        self,
        site: Site,
        *,
        fetcher: Fetcher,
        exporter: Exporter,
        dedup: DedupStore | None = None,
        alerts: Sequence[AlertHook] = (),
        rejects_path: str | Path | None = None,
        export_all: bool = False,
        max_pages: int | None = None,
        workers: int = 8,
    ) -> None:
        self.site = site
        self.fetcher = fetcher
        self.exporter = exporter
        self.dedup = dedup or DedupStore(":memory:")
        self.alerts = alerts
        self.rejects_path = Path(rejects_path) if rejects_path else None
        self.export_all = export_all
        self.max_pages = max_pages
        self.workers = workers

        self.stats = RunStats()
        self.monitor = HealthMonitor.for_model(site.item_model, site.health)
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._queued: set[str] = set()
        self._keys_this_run: set[str] = set()
        self._rejects: IO[str] | None = None

    async def run(self) -> RunReport:
        started = datetime.now(timezone.utc)
        if self.rejects_path:
            self.rejects_path.parent.mkdir(parents=True, exist_ok=True)
            self._rejects = self.rejects_path.open("w", encoding="utf-8")
        try:
            await self._crawl()
            self.exporter.close()
        except BaseException:
            self.exporter.abort()
            self.dedup.rollback()
            raise
        finally:
            if self._rejects:
                self._rejects.close()
        # Only record items as seen once they are safely exported.
        self.dedup.commit()

        health = self.monitor.evaluate(
            pages_ok=self.stats.pages_fetched, pages_failed=self.stats.pages_failed
        )
        report = RunReport(
            site=self.site.name,
            started_at=started,
            finished_at=datetime.now(timezone.utc),
            stats=self.stats,
            health=health,
        )
        if not report.healthy:
            for hook in self.alerts:
                await hook.send(report)
        return report

    async def _crawl(self) -> None:
        for url in self.site.start_urls:
            self._enqueue(url)
        tasks = [asyncio.create_task(self._worker()) for _ in range(self.workers)]
        try:
            await self._queue.join()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def _enqueue(self, url: str) -> None:
        if url in self._queued:
            return
        if self.max_pages is not None and len(self._queued) >= self.max_pages:
            log.debug("max pages reached, skipping %s", url)
            return
        self._queued.add(url)
        self._queue.put_nowait(url)

    async def _worker(self) -> None:
        while True:
            url = await self._queue.get()
            try:
                await self._process(url)
            except Exception:
                # A bug in one page's handling shouldn't kill the crawl; it is
                # counted and surfaces in the health report.
                log.exception("unexpected error processing %s", url)
                self._page_failed(url)
            finally:
                self._queue.task_done()

    def _page_failed(self, url: str) -> None:
        self.stats.pages_failed += 1
        self.stats.failed_urls.append(url)

    async def _process(self, url: str) -> None:
        try:
            response = await self.fetcher.fetch(url)
        except FetchError as exc:
            log.error("giving up on %s", exc)
            self._page_failed(url)
            return
        if response.status_code >= 400:
            log.error("%s: HTTP %d", url, response.status_code)
            self._page_failed(url)
            return

        page = Page(url=str(response.url), status=response.status_code, text=response.text)
        try:
            results = list(self.site.parse(page))
        except Exception:
            log.exception("parse() failed on %s", url)
            self._page_failed(url)
            return

        self.stats.pages_fetched += 1
        n_items = 0
        for result in results:
            if isinstance(result, Request):
                self._enqueue(result.url)
            else:
                n_items += 1
                self._handle_item(result, page.url)
        log.info("%s: %d items", page.url, n_items)

    def _handle_item(self, raw: dict[str, Any], source: str) -> None:
        stats = self.stats
        stats.items_extracted += 1
        try:
            item = self.site.item_model.model_validate(raw)
        except ValidationError as exc:
            stats.items_invalid += 1
            self.monitor.record(raw, valid=False)
            log.warning("invalid item from %s: %s", source, _short_errors(exc))
            if self._rejects:
                record = {"source": source, "raw": raw, "errors": exc.errors(include_url=False)}
                self._rejects.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")
            return

        stats.items_valid += 1
        self.monitor.record(raw, valid=True)
        key = self.site.item_key(item)
        if key in self._keys_this_run:
            # Same item listed twice in one crawl (e.g. on two category pages).
            stats.items_unchanged += 1
            return
        self._keys_this_run.add(key)
        status = self.dedup.check(self.site.name, key, content_hash(item))
        if status is Status.NEW:
            stats.items_new += 1
        elif status is Status.UPDATED:
            stats.items_updated += 1
        else:
            stats.items_unchanged += 1
            if not self.export_all:
                return
        self.exporter.write(key, item.model_dump(mode="json"))
        stats.items_exported += 1
