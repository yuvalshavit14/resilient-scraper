"""Schema validation: bad items are counted, logged and kept for inspection."""

import json
import logging
from decimal import Decimal

import pytest
from helpers import CATALOGUE, fixture_html, make_fetcher, serve
from pydantic import ValidationError

from resilient_scraper import Runner
from resilient_scraper.exporters import JsonlExporter

GOOD = {
    "title": "A Light in the Attic",
    "price": "£51.77",
    "rating": "Three",
    "availability": "In stock",
    "url": CATALOGUE + "a-light-in-the-attic_1000/index.html",
}


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("price", "£51.77", Decimal("51.77")),
        ("price", "£1,051.00", Decimal("1051.00")),
        ("rating", "Five", 5),
        ("title", "  Sharp   Objects \n", "Sharp Objects"),
    ],
)
def test_cleans_raw_values(books_site, field, value, expected):
    book = books_site.item_model.model_validate({**GOOD, field: value})
    assert getattr(book, field) == expected


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("price", None),
        ("price", "£"),
        ("price", "£0.00"),
        ("rating", "Six"),
        ("rating", None),
        ("title", "   "),
        ("url", "not a url"),
    ],
)
def test_rejects_bad_values(books_site, field, value):
    with pytest.raises(ValidationError):
        books_site.item_model.model_validate({**GOOD, field: value})


async def test_invalid_items_are_counted_logged_and_written_to_rejects(
    books_site, tmp_path, caplog
):
    # Break one book: drop its price element.
    html = fixture_html("books_page_50.html")
    html = html.replace('<p class="price_color">', '<p class="price_gone">', 1)
    pages = {CATALOGUE + "page-1.html": html}
    out, rejects = tmp_path / "out.jsonl", tmp_path / "rejects.jsonl"

    caplog.set_level(logging.WARNING)
    async with make_fetcher(serve(pages)) as fetcher:
        runner = Runner(
            books_site, fetcher=fetcher, exporter=JsonlExporter(out), rejects_path=rejects
        )
        report = await runner.run()

    assert report.stats.items_extracted == 20
    assert report.stats.items_invalid == 1
    assert report.stats.items_exported == 19
    assert "invalid item" in caplog.text and "price" in caplog.text

    (reject,) = [json.loads(line) for line in rejects.read_text().splitlines()]
    assert reject["raw"]["price"] is None
    assert reject["errors"][0]["loc"] == ["price"]
    # 1 in 20 is above the example's 2% limit, so the run is flagged too.
    assert not report.healthy
