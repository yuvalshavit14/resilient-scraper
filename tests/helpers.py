"""Shared test helpers: recorded pages, a fake HTTP server and an instant sleep."""

from __future__ import annotations

import random
from collections.abc import Callable
from pathlib import Path

import httpx

from resilient_scraper import FetchConfig, Fetcher

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CATALOGUE = "https://books.toscrape.com/catalogue/"


def fixture_html(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class Recorder:
    """Stands in for asyncio.sleep so backoff tests run instantly."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def serve(pages: dict[str, str | int]) -> Callable[[httpx.Request], httpx.Response]:
    """A MockTransport handler serving HTML by URL, or a bare status code. 404 otherwise."""

    def handler(request: httpx.Request) -> httpx.Response:
        page = pages.get(str(request.url), 404)
        if isinstance(page, int):
            return httpx.Response(page)
        return httpx.Response(200, text=page, headers={"Content-Type": "text/html"})

    return handler


def make_fetcher(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    sleep: Recorder | None = None,
    **config,
) -> Fetcher:
    config.setdefault("rate_per_domain", None)
    config.setdefault("obey_robots", False)
    return Fetcher(
        FetchConfig(**config),
        transport=httpx.MockTransport(handler),
        sleep=sleep or Recorder(),
        rng=random.Random(42),
    )
