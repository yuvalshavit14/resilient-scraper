"""The interface a site module implements."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar
from urllib.parse import urljoin

from parsel import Selector, SelectorList
from pydantic import BaseModel

from resilient_scraper.health import HealthPolicy


@dataclass(frozen=True)
class Request:
    """A URL the crawler should fetch next."""

    url: str


@dataclass
class Page:
    """A fetched page handed to `Site.parse`."""

    url: str
    status: int
    text: str
    _selector: Selector | None = field(default=None, repr=False)

    @property
    def selector(self) -> Selector:
        if self._selector is None:
            self._selector = Selector(text=self.text)
        return self._selector

    def css(self, query: str) -> SelectorList[Selector]:
        return self.selector.css(query)

    def xpath(self, query: str) -> SelectorList[Selector]:
        return self.selector.xpath(query)

    def urljoin(self, href: str) -> str:
        return urljoin(self.url, href)

    def follow(self, href: str) -> Request:
        return Request(self.urljoin(href))


class Site:
    """Base class for a site module.

    Subclasses set the class attributes and implement `parse`. `parse` yields
    raw item dicts (validated later against `item_model`) and `Request`s for
    pages to crawl next. Keep `parse` dumb: pull strings out of the HTML and let
    the pydantic model do the cleaning, so a layout change shows up as a
    validation or empty-field problem instead of silently wrong data.
    """

    name: ClassVar[str]
    start_urls: ClassVar[Sequence[str]]
    item_model: ClassVar[type[BaseModel]]
    # Field that identifies an item across runs. None means "the whole item",
    # so any change produces a new record instead of an update.
    key_field: ClassVar[str | None] = "url"
    health: ClassVar[HealthPolicy] = HealthPolicy()

    def parse(self, page: Page) -> Iterable[dict[str, Any] | Request]:
        raise NotImplementedError

    def item_key(self, item: BaseModel) -> str:
        if self.key_field is None:
            return content_hash(item)
        return str(getattr(item, self.key_field))


def content_hash(item: BaseModel) -> str:
    payload = json.dumps(item.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()
