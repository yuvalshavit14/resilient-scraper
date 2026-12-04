"""The books.toscrape.com example, parsed from recorded pages."""

from decimal import Decimal

import pytest
from helpers import CATALOGUE, fixture_html, make_fetcher, serve

from resilient_scraper import Page, Request, Runner
from resilient_scraper.exporters import JsonlExporter


def parse(site, url, fixture):
    results = list(site.parse(Page(url=url, status=200, text=fixture_html(fixture))))
    items = [r for r in results if isinstance(r, dict)]
    requests = [r for r in results if isinstance(r, Request)]
    return items, requests


def test_parses_every_book_on_a_listing_page(books_site):
    items, requests = parse(books_site, CATALOGUE + "page-1.html", "books_page_1.html")

    assert len(items) == 20
    book = books_site.item_model.model_validate(items[0])
    assert book.title == "A Light in the Attic"
    assert book.price == Decimal("51.77")
    assert book.rating == 3
    assert book.availability == "In stock"
    assert str(book.url) == CATALOGUE + "a-light-in-the-attic_1000/index.html"
    assert requests == [Request(CATALOGUE + "page-2.html")]


def test_last_page_stops_pagination(books_site):
    items, requests = parse(books_site, CATALOGUE + "page-50.html", "books_page_50.html")
    assert len(items) == 20
    assert requests == []


@pytest.mark.parametrize(
    "fixture", ["books_page_1.html", "books_page_2.html", "books_page_50.html"]
)
def test_every_recorded_book_validates(books_site, fixture):
    items, _ = parse(books_site, CATALOGUE + "page-1.html", fixture)
    books = [books_site.item_model.model_validate(item) for item in items]
    assert all(1 <= b.rating <= 5 and b.price > 0 for b in books)
    assert len({b.url for b in books}) == 20


async def test_crawl_follows_pagination(books_site, books_pages, tmp_path):
    out = tmp_path / "books.jsonl"
    async with make_fetcher(serve(books_pages)) as fetcher:
        report = await Runner(books_site, fetcher=fetcher, exporter=JsonlExporter(out)).run()

    assert report.healthy, report.summary()
    assert report.stats.pages_fetched == 3
    assert report.stats.items_valid == 60
    assert report.stats.items_exported == 60
    assert len(out.read_text().splitlines()) == 60
