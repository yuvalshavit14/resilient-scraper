"""HTTP fetching with per-domain limits, retries, proxy rotation and robots.txt."""

from __future__ import annotations

import asyncio
import itertools
import logging
import random
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import TracebackType
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from resilient_scraper._version import __version__
from resilient_scraper.retry import RetryPolicy, parse_retry_after
from resilient_scraper.throttle import RateLimiter

log = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    f"resilient-scraper/{__version__} (+https://github.com/yuvalshavit14/resilient-scraper)"
)
# When a server answers 429 we halve our request rate for that domain, down to this floor.
SLOWEST_INTERVAL = 30.0


class FetchError(Exception):
    def __init__(self, url: str, reason: str, attempts: int = 0) -> None:
        super().__init__(f"{url}: {reason}" + (f" after {attempts} attempts" if attempts else ""))
        self.url = url
        self.reason = reason
        self.attempts = attempts


class RobotsDisallowed(FetchError):
    pass


@dataclass(frozen=True)
class FetchConfig:
    concurrency_per_domain: int = 2
    # Requests per second per domain. None disables pacing (concurrency still applies).
    rate_per_domain: float | None = 1.0
    timeout: float = 20.0
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    # Proxy URLs, used round-robin. A retry goes out through the next proxy.
    proxies: Sequence[str] = ()
    user_agent: str = DEFAULT_USER_AGENT
    headers: Mapping[str, str] = field(default_factory=dict)
    obey_robots: bool = True


ClientFactory = Callable[[str | None], httpx.AsyncClient]


@dataclass
class _Domain:
    semaphore: asyncio.Semaphore
    limiter: RateLimiter
    robots: RobotFileParser | None = None
    robots_checked: bool = False
    robots_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class Fetcher:
    """Fetches URLs politely and retries the failures worth retrying.

    Retried: connection errors, timeouts, 429 and 5xx gateway-style statuses.
    Not retried: everything else, including 403 and 404. Those are returned to
    the caller, because hammering a page that says "forbidden" doesn't help.
    """

    def __init__(
        self,
        config: FetchConfig | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        client_factory: ClientFactory | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self.config = config or FetchConfig()
        self._transport = transport
        self._sleep = sleep
        self._rng = rng or random.Random()
        factory = client_factory or self._make_client
        self._clients = [factory(proxy) for proxy in self.config.proxies] or [factory(None)]
        self._rotation = itertools.cycle(self._clients)
        self._domains: dict[str, _Domain] = {}

    def _make_client(self, proxy: str | None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            proxy=proxy,
            transport=self._transport,
            timeout=self.config.timeout,
            follow_redirects=True,
            headers={"User-Agent": self.config.user_agent, **self.config.headers},
        )

    async def __aenter__(self) -> Fetcher:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await asyncio.gather(*(client.aclose() for client in self._clients))

    def _domain(self, url: str) -> _Domain:
        host = urlsplit(url).netloc.lower()
        if host not in self._domains:
            self._domains[host] = _Domain(
                semaphore=asyncio.Semaphore(self.config.concurrency_per_domain),
                limiter=RateLimiter(self.config.rate_per_domain, sleep=self._sleep),
            )
        return self._domains[host]

    async def fetch(self, url: str) -> httpx.Response:
        domain = self._domain(url)
        if self.config.obey_robots:
            await self._check_robots(url, domain)
        return await self._get(url, domain)

    async def _get(self, url: str, domain: _Domain) -> httpx.Response:
        policy = self.config.retry
        reason = ""
        for attempt in range(1, policy.max_attempts + 1):
            client = next(self._rotation)
            response: httpx.Response | None = None
            retry_after: float | None = None
            async with domain.semaphore:
                await domain.limiter.acquire()
                try:
                    response = await client.get(url)
                except httpx.TransportError as exc:  # includes timeouts
                    reason = type(exc).__name__ + (f": {exc}" if str(exc) else "")

            if response is not None:
                if response.status_code not in policy.statuses:
                    return response
                reason = f"HTTP {response.status_code}"
                retry_after = parse_retry_after(response.headers.get("Retry-After"))
                if response.status_code == 429:
                    self._slow_down(url, domain)

            if attempt == policy.max_attempts:
                break
            delay = policy.delay(attempt, self._rng, retry_after)
            log.warning(
                "%s: %s, retry %d/%d in %.1fs", url, reason, attempt, policy.max_attempts - 1, delay
            )
            await self._sleep(delay)

        raise FetchError(url, reason, policy.max_attempts)

    def _slow_down(self, url: str, domain: _Domain) -> None:
        current = domain.limiter.interval
        slower = min(SLOWEST_INTERVAL, max(current * 2, 1.0))
        if slower > current:
            domain.limiter.slow_down_to(slower)
            log.warning("%s: rate limited, pacing this domain at 1 request per %.1fs", url, slower)

    async def _check_robots(self, url: str, domain: _Domain) -> None:
        async with domain.robots_lock:
            if not domain.robots_checked:
                domain.robots = await self._load_robots(url, domain)
                domain.robots_checked = True
        if domain.robots is not None and not domain.robots.can_fetch(self.config.user_agent, url):
            raise RobotsDisallowed(url, "disallowed by robots.txt")

    async def _load_robots(self, url: str, domain: _Domain) -> RobotFileParser:
        parts = urlsplit(url)
        robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
        parser = RobotFileParser(robots_url)
        try:
            response = await self._get(robots_url, domain)
        except FetchError as exc:
            # RFC 9309: if robots.txt is unreachable because of server or network
            # errors, assume everything is disallowed.
            log.error("%s unreachable (%s); treating the site as disallowed", robots_url, exc)
            parser.disallow_all = True
            return parser

        if response.status_code >= 400:
            # No robots.txt (or not accessible): no restrictions.
            parser.allow_all = True
            return parser

        parser.parse(response.text.splitlines())
        delay = parser.crawl_delay(self.config.user_agent)
        if delay:
            domain.limiter.slow_down_to(float(delay))
            log.info("%s asks for Crawl-delay %ss, honouring it", robots_url, delay)
        return parser
