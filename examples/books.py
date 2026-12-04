"""Every book on books.toscrape.com, a sandbox site built for scraping practice.

    resilient-scraper run examples/books.py --out books.jsonl

The listing pages carry everything we need (title, price, rating, stock), so
the crawl is 50 requests for 1000 books instead of 1050.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field, HttpUrl, field_validator

from resilient_scraper import HealthPolicy, Page, Request, Site

RATINGS = {"One": 1, "Two": 2, "Three": 3, "Four": 4, "Five": 5}


class Book(BaseModel):
    title: str = Field(min_length=1)
    price: Decimal = Field(gt=0, decimal_places=2)
    currency: str = "GBP"
    rating: int = Field(ge=1, le=5)
    availability: str = Field(min_length=1)
    url: HttpUrl

    @field_validator("title", "availability", mode="before")
    @classmethod
    def squash_whitespace(cls, value: Any) -> Any:
        return " ".join(value.split()) if isinstance(value, str) else value

    @field_validator("price", mode="before")
    @classmethod
    def parse_price(cls, value: Any) -> Any:
        # "£51.77" -> "51.77". Anything without digits is left alone and fails validation.
        if isinstance(value, str):
            match = re.search(r"\d+(?:\.\d+)?", value.replace(",", ""))
            return match.group() if match else value
        return value

    @field_validator("rating", mode="before")
    @classmethod
    def parse_rating(cls, value: Any) -> Any:
        # The rating is a CSS class: <p class="star-rating Three">.
        return RATINGS.get(value, value) if isinstance(value, str) else value


class BooksSite(Site):
    name = "books"
    start_urls = ("https://books.toscrape.com/catalogue/page-1.html",)
    item_model = Book
    key_field = "url"
    health = HealthPolicy(max_invalid_ratio=0.02, max_empty_ratio=0.05, min_items=20)

    def parse(self, page: Page) -> Iterator[dict[str, Any] | Request]:
        for card in page.css("article.product_pod"):
            link = card.css("h3 a")
            href = link.attrib.get("href")
            classes = (card.css("p.star-rating::attr(class)").get() or "").split()
            yield {
                "title": link.attrib.get("title"),
                "price": card.css("p.price_color::text").get(),
                "rating": next((c for c in classes if c in RATINGS), None),
                "availability": " ".join(card.css("p.availability::text").getall()),
                "url": page.urljoin(href) if href else None,
            }

        next_href = page.css("li.next a::attr(href)").get()
        if next_href:
            yield page.follow(next_href)
