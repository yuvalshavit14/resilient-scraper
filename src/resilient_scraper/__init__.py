"""A small toolkit for scrapers that keep working after week one."""

from resilient_scraper._version import __version__
from resilient_scraper.alerts import StdoutAlert, WebhookAlert
from resilient_scraper.dedup import DedupStore
from resilient_scraper.fetcher import FetchConfig, Fetcher, FetchError
from resilient_scraper.health import HealthPolicy
from resilient_scraper.report import RunReport
from resilient_scraper.retry import RetryPolicy
from resilient_scraper.runner import Runner
from resilient_scraper.site import Page, Request, Site

__all__ = [
    "DedupStore",
    "FetchConfig",
    "FetchError",
    "Fetcher",
    "HealthPolicy",
    "Page",
    "Request",
    "RetryPolicy",
    "RunReport",
    "Runner",
    "Site",
    "StdoutAlert",
    "WebhookAlert",
    "__version__",
]
