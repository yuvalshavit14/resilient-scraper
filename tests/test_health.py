"""'Site changed' detection and alert hooks."""

import io
import json

import httpx
from helpers import CATALOGUE, make_fetcher, serve

from resilient_scraper import HealthPolicy, Runner, StdoutAlert, WebhookAlert
from resilient_scraper.exporters import JsonlExporter
from resilient_scraper.health import HealthMonitor


class RecordingAlert:
    def __init__(self):
        self.reports = []

    async def send(self, report):
        self.reports.append(report)


async def crawl(site, pages, tmp_path, **kwargs):
    alert = RecordingAlert()
    async with make_fetcher(serve(pages)) as fetcher:
        runner = Runner(
            site,
            fetcher=fetcher,
            exporter=JsonlExporter(tmp_path / "out.jsonl"),
            alerts=[alert],
            **kwargs,
        )
        report = await runner.run()
    return report, alert


def test_monitor_flags_fields_that_go_empty():
    monitor = HealthMonitor(["title", "price"], HealthPolicy(max_empty_ratio=0.1), ["title"])
    for i in range(10):
        monitor.record({"title": f"book {i}", "price": None if i < 3 else "1.00"}, valid=True)
    report = monitor.evaluate(pages_ok=1, pages_failed=0)

    assert not report.healthy
    assert report.empty_ratios == {"title": 0.0, "price": 0.3}
    assert report.problems == ["field 'price' empty in 30.0% of items (limit 10%)"]


def test_monitor_ignores_optional_fields_the_parser_never_sets():
    monitor = HealthMonitor(["title", "currency"], HealthPolicy(), required=["title"])
    monitor.record({"title": "x"}, valid=True)
    assert monitor.evaluate(pages_ok=1, pages_failed=0).healthy


def test_per_field_overrides():
    policy = HealthPolicy(max_empty_ratio=0.1, empty_ratio_overrides={"subtitle": 0.9})
    monitor = HealthMonitor(["subtitle"], policy)
    for i in range(10):
        monitor.record({"subtitle": "x" if i == 0 else ""}, valid=True)
    assert monitor.evaluate(pages_ok=1, pages_failed=0).healthy


async def test_healthy_run_fires_no_alert(books_site, books_pages, tmp_path):
    report, alert = await crawl(books_site, books_pages, tmp_path)
    assert report.healthy
    assert alert.reports == []


async def test_redesign_is_detected_and_alert_fires(books_site, books_pages, tmp_path):
    # The site renames its price class. Every page still returns 200 and
    # still has 20 products, so nothing crashes; the data is just wrong.
    redesigned = {
        url: html.replace("price_color", "price-now") for url, html in books_pages.items()
    }

    report, alert = await crawl(books_site, redesigned, tmp_path)

    assert not report.healthy
    assert report.stats.pages_failed == 0
    assert report.stats.items_extracted == 60
    assert report.health.empty_ratios["price"] == 1.0
    assert alert.reports == [report]
    assert any("'price' empty in 100.0%" in p for p in report.health.problems)
    assert any("60 of 60 items failed validation" in p for p in report.health.problems)


async def test_page_with_no_products_is_unhealthy(books_site, tmp_path):
    pages = {CATALOGUE + "page-1.html": "<html><body>Please verify you are human</body></html>"}
    report, alert = await crawl(books_site, pages, tmp_path)
    assert not report.healthy
    assert "extracted 0 items, expected at least 20" in report.health.problems
    assert alert.reports


async def test_failing_pages_make_the_run_unhealthy(books_site, books_pages, tmp_path):
    books_pages[CATALOGUE + "page-2.html"] = 500
    report, _ = await crawl(books_site, books_pages, tmp_path)
    assert report.stats.pages_failed == 1
    assert report.stats.failed_urls == [CATALOGUE + "page-2.html"]
    assert any("1 of 2 pages failed" in p for p in report.health.problems)


async def test_a_parse_bug_is_counted_not_fatal(books_site, books_pages, tmp_path):
    original = books_site.parse

    def flaky_parse(page):
        if page.url.endswith("page-2.html"):
            raise RuntimeError("boom")
        return original(page)

    books_site.parse = flaky_parse
    report, _ = await crawl(books_site, books_pages, tmp_path)
    assert report.stats.pages_failed == 1
    assert report.stats.items_valid == 20


async def test_stdout_alert(books_site, tmp_path):
    report, _ = await crawl(books_site, {CATALOGUE + "page-1.html": "<html></html>"}, tmp_path)
    stream = io.StringIO()
    await StdoutAlert(stream).send(report)
    assert stream.getvalue().startswith("ALERT: books looks broken")
    assert "extracted 0 items" in stream.getvalue()


async def test_webhook_alert_posts_json(books_site, tmp_path):
    report, _ = await crawl(books_site, {CATALOGUE + "page-1.html": "<html></html>"}, tmp_path)
    received = []

    def hook(request):
        received.append(json.loads(request.content))
        return httpx.Response(200)

    alert = WebhookAlert("https://hooks.example/x", transport=httpx.MockTransport(hook))
    await alert.send(report)

    (payload,) = received
    assert "books run unhealthy" in payload["text"]
    assert payload["report"]["healthy"] is False
    assert payload["report"]["stats"]["items_extracted"] == 0


async def test_broken_webhook_is_logged_not_raised(books_site, tmp_path, caplog):
    report, _ = await crawl(books_site, {CATALOGUE + "page-1.html": "<html></html>"}, tmp_path)
    alert = WebhookAlert(
        "https://hooks.example/x", transport=httpx.MockTransport(lambda r: httpx.Response(500))
    )
    await alert.send(report)
    assert "webhook alert failed" in caplog.text
