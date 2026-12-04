from __future__ import annotations

import pytest
from helpers import CATALOGUE, ROOT, fixture_html

from resilient_scraper import Site
from resilient_scraper.loader import load_site


@pytest.fixture
def books_site() -> Site:
    return load_site(ROOT / "examples" / "books.py")


@pytest.fixture
def books_pages() -> dict[str, str]:
    """A three page catalogue: real pages 1 and 2, then the real last page
    (no "next" link) standing in for page 3. 60 distinct books."""
    return {
        CATALOGUE + "page-1.html": fixture_html("books_page_1.html"),
        CATALOGUE + "page-2.html": fixture_html("books_page_2.html"),
        CATALOGUE + "page-3.html": fixture_html("books_page_50.html"),
    }
