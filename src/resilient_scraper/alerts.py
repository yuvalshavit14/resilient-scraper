"""Alert hooks, fired when a run is unhealthy."""

from __future__ import annotations

import logging
import sys
from typing import Protocol, TextIO

import httpx

from resilient_scraper.report import RunReport

log = logging.getLogger(__name__)


class AlertHook(Protocol):
    async def send(self, report: RunReport) -> None: ...


class StdoutAlert:
    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream

    async def send(self, report: RunReport) -> None:
        stream = self._stream or sys.stdout
        stream.write(f"ALERT: {report.site} looks broken, the site may have changed\n")
        for problem in report.health.problems:
            stream.write(f"  - {problem}\n")
        stream.flush()


class WebhookAlert:
    """POSTs a JSON alert. The `text` field makes it work as-is with Slack and
    Mattermost incoming webhooks; `report` carries the full run report."""

    def __init__(
        self,
        url: str,
        *,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.url = url
        self._timeout = timeout
        self._transport = transport

    async def send(self, report: RunReport) -> None:
        text = f"[resilient-scraper] {report.site} run unhealthy:\n" + "\n".join(
            f"- {problem}" for problem in report.health.problems
        )
        payload = {"text": text, "report": report.to_dict()}
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(self.url, json=payload)
                response.raise_for_status()
        except httpx.HTTPError as exc:
            # A broken alert channel must not hide the original problem.
            log.error("webhook alert failed: %s", exc)
