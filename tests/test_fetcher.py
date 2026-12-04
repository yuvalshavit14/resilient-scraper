"""Retries, backoff, pacing, per-domain limits, proxies and robots.txt, all
against httpx.MockTransport. No real network, no real sleeping."""

import asyncio
import random
from datetime import datetime, timezone

import httpx
import pytest
from helpers import Recorder, make_fetcher

from resilient_scraper import FetchConfig, Fetcher, FetchError, RetryPolicy
from resilient_scraper.fetcher import RobotsDisallowed
from resilient_scraper.retry import parse_retry_after
from resilient_scraper.throttle import RateLimiter

URL = "https://example.com/page"


def scripted(*responses):
    """Handler that plays back responses (status codes or exceptions) in order."""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        step = responses[min(len(calls), len(responses)) - 1]
        if isinstance(step, Exception):
            raise step
        return httpx.Response(step, text=f"status {step}")

    handler.calls = calls
    return handler


async def test_retries_5xx_then_succeeds():
    handler = scripted(503, 502, 200)
    sleep = Recorder()
    async with make_fetcher(handler, sleep=sleep) as fetcher:
        response = await fetcher.fetch(URL)

    assert response.status_code == 200
    assert len(handler.calls) == 3
    assert len(sleep.delays) == 2


async def test_retries_timeouts_and_connection_errors():
    handler = scripted(httpx.ReadTimeout("slow"), httpx.ConnectError("refused"), 200)
    async with make_fetcher(handler) as fetcher:
        response = await fetcher.fetch(URL)
    assert response.status_code == 200
    assert len(handler.calls) == 3


async def test_gives_up_after_max_attempts():
    handler = scripted(httpx.ReadTimeout("slow"))
    retry = RetryPolicy(max_attempts=4)
    async with make_fetcher(handler, retry=retry) as fetcher:
        with pytest.raises(FetchError) as exc_info:
            await fetcher.fetch(URL)

    assert len(handler.calls) == 4
    assert exc_info.value.attempts == 4
    assert "ReadTimeout" in exc_info.value.reason


@pytest.mark.parametrize("status", [403, 404, 410])
async def test_does_not_retry_client_errors(status):
    handler = scripted(status)
    async with make_fetcher(handler) as fetcher:
        response = await fetcher.fetch(URL)
    assert response.status_code == status
    assert len(handler.calls) == 1


async def test_429_honours_retry_after_and_slows_the_domain_down():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return httpx.Response(200)

    sleep = Recorder()
    async with make_fetcher(handler, sleep=sleep, rate_per_domain=2.0) as fetcher:
        await fetcher.fetch(URL)
        interval = fetcher._domain(URL).limiter.interval

    assert sleep.delays[0] >= 7
    assert interval >= 1.0  # was 0.5s at 2 req/s


def test_backoff_is_jittered_exponential_and_capped():
    policy = RetryPolicy(base_delay=1.0, max_delay=10.0)
    rng = random.Random(0)
    for attempt, ceiling in [(1, 1), (2, 2), (3, 4), (4, 8), (5, 10), (9, 10)]:
        delays = [policy.backoff(attempt, rng) for _ in range(200)]
        assert all(0 <= d <= ceiling for d in delays)
        assert max(delays) > ceiling * 0.8  # actually uses the range
        assert len(set(delays)) > 100  # and is jittered, not fixed


def test_parse_retry_after():
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    assert parse_retry_after("30") == 30
    assert parse_retry_after("Thu, 01 Jan 2026 12:00:45 GMT", now=now) == 45
    assert parse_retry_after("Thu, 01 Jan 2026 11:00:00 GMT", now=now) == 0
    assert parse_retry_after("soon") is None
    assert parse_retry_after(None) is None


async def test_concurrency_is_limited_per_domain():
    in_flight: dict[str, int] = {}
    peak: dict[str, int] = {}
    peak_total = 0

    async def handler(request):
        nonlocal peak_total
        host = request.url.host
        in_flight[host] = in_flight.get(host, 0) + 1
        peak[host] = max(peak.get(host, 0), in_flight[host])
        peak_total = max(peak_total, sum(in_flight.values()))
        await asyncio.sleep(0.01)
        in_flight[host] -= 1
        return httpx.Response(200)

    urls = [f"https://{host}/{i}" for host in ("a.example", "b.example") for i in range(10)]
    async with make_fetcher(handler, concurrency_per_domain=2) as fetcher:
        await asyncio.gather(*(fetcher.fetch(url) for url in urls))

    assert peak == {"a.example": 2, "b.example": 2}
    assert peak_total == 4  # domains don't wait on each other


async def test_rate_limiter_spaces_requests():
    sleep = Recorder()
    limiter = RateLimiter(rate=2.0, clock=lambda: 100.0, sleep=sleep)
    await asyncio.gather(*(limiter.acquire() for _ in range(4)))
    assert sleep.delays == [0.5, 1.0, 1.5]


async def test_retry_goes_out_through_the_next_proxy():
    used = []

    def client_for(proxy):
        def handler(request):
            used.append(proxy)
            return httpx.Response(503 if proxy == "http://p1:8080" else 200)

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    config = FetchConfig(
        proxies=["http://p1:8080", "http://p2:8080"], rate_per_domain=None, obey_robots=False
    )
    async with Fetcher(config, client_factory=client_for, sleep=Recorder()) as fetcher:
        response = await fetcher.fetch(URL)

    assert response.status_code == 200
    assert used == ["http://p1:8080", "http://p2:8080"]


def robots_site(robots):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            if isinstance(robots, int):
                return httpx.Response(robots)
            return httpx.Response(200, text=robots)
        return httpx.Response(200, text="ok")

    handler.calls = calls
    return handler


async def test_robots_txt_is_respected_and_fetched_once():
    handler = robots_site("User-agent: *\nDisallow: /private\nCrawl-delay: 5\n")
    async with make_fetcher(handler, obey_robots=True) as fetcher:
        await fetcher.fetch("https://example.com/public")
        await fetcher.fetch("https://example.com/public/2")
        with pytest.raises(RobotsDisallowed):
            await fetcher.fetch("https://example.com/private/x")
        assert fetcher._domain(URL).limiter.interval == 5

    assert handler.calls.count("/robots.txt") == 1
    assert "/private/x" not in handler.calls


async def test_missing_robots_txt_allows_everything():
    async with make_fetcher(robots_site(404), obey_robots=True) as fetcher:
        assert (await fetcher.fetch("https://example.com/anything")).status_code == 200


async def test_unreachable_robots_txt_means_disallowed():
    async with make_fetcher(robots_site(503), obey_robots=True) as fetcher:
        with pytest.raises(RobotsDisallowed):
            await fetcher.fetch("https://example.com/anything")
