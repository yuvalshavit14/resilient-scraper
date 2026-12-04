# resilient-scraper

[![CI](https://github.com/yuvalshavit14/resilient-scraper/actions/workflows/ci.yml/badge.svg)](https://github.com/yuvalshavit14/resilient-scraper/actions/workflows/ci.yml)

A Python template for scrapers that keep working after week one.

Most scrapers work on day one. Then the site renames a CSS class, starts
answering 429, or a proxy dies, and the job keeps exiting 0 while it writes
nulls. Nobody notices until a customer does.

Here the site-specific part is one small file: where to start, what to extract,
what a valid item looks like. Everything that keeps it running is shared and
tested: polite fetching with retries, schema validation, deduplication across
runs, and a health check that fails the run (and pings you) when the output
stops looking right.

## Quickstart

Requires Python 3.10+. With [uv](https://docs.astral.sh/uv/):

```sh
git clone https://github.com/yuvalshavit14/resilient-scraper
cd resilient-scraper
uv sync
uv run resilient-scraper run examples/books.py --out books.jsonl
```

Or with pip: `pip install -e .` and then `resilient-scraper run ...`.

The example crawls [books.toscrape.com](https://books.toscrape.com), a sandbox
site made for scraping practice: 50 listing pages, 1000 books, about a minute at
the default 1 request per second.

```
books: HEALTHY in 50.5s
  pages  50 fetched, 0 failed
  items  1000 extracted, 1000 valid, 0 invalid
  dedup  1000 new, 0 updated, 0 unchanged -> 1000 exported
```

```json
{"title": "A Light in the Attic", "price": "51.77", "currency": "GBP", "rating": 3, "availability": "In stock", "url": "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html"}
```

Run it again and it exports nothing, because nothing changed. Change a price
and only that book is exported.

## Writing a site module

A site module is a Python file with a pydantic model and a `Site` subclass.
This is [examples/books.py](examples/books.py), shortened:

```python
from decimal import Decimal
from pydantic import BaseModel, Field, HttpUrl, field_validator
from resilient_scraper import HealthPolicy, Page, Site


class Book(BaseModel):
    title: str = Field(min_length=1)
    price: Decimal = Field(gt=0)
    rating: int = Field(ge=1, le=5)
    availability: str = Field(min_length=1)
    url: HttpUrl

    @field_validator("price", mode="before")
    @classmethod
    def parse_price(cls, value):
        return value.lstrip("£") if isinstance(value, str) else value


class BooksSite(Site):
    name = "books"                     # namespace for dedup state
    start_urls = ["https://books.toscrape.com/catalogue/page-1.html"]
    item_model = Book
    key_field = "url"                  # identifies an item across runs
    health = HealthPolicy(max_invalid_ratio=0.02, min_items=20)

    def parse(self, page: Page):
        for card in page.css("article.product_pod"):
            yield {
                "title": card.css("h3 a::attr(title)").get(),
                "price": card.css("p.price_color::text").get(),
                ...
            }
        if next_href := page.css("li.next a::attr(href)").get():
            yield page.follow(next_href)
```

`parse` yields raw dicts (items) and `page.follow(...)` requests (more pages to
crawl). `page.css()` and `page.xpath()` are [parsel](https://parsel.readthedocs.io)
selectors.

Keep `parse` dumb: pull strings out of the HTML and do the cleaning in the
model's validators. When the markup changes, a selector returns `None`, the
item fails validation, and the health check sees it. If `parse` converts and
defaults values itself, a redesign produces plausible-looking wrong data
instead.

Then:

```sh
resilient-scraper run path/to/mysite.py --out mysite.jsonl
```

## Reliability features

**Fetching** ([fetcher.py](src/resilient_scraper/fetcher.py))
- Async (httpx) with a per-domain concurrency limit (`--concurrency`, default 2)
  and request rate (`--rate`, default 1/s). Domains don't block each other.
- Retries connection errors, timeouts, 429 and 500/502/503/504 with exponential
  backoff and full jitter. `Retry-After` is honoured.
- A 429 also halves the request rate for that domain for the rest of the run.
- 403, 404 and other client errors are not retried; the page is counted as failed.
- Optional proxy rotation (`--proxies proxies.txt`, one URL per line). A retry
  goes out through the next proxy.
- robots.txt is checked per domain, including `Crawl-delay`.

**Validation**
- Every item goes through the pydantic model. Items that fail are counted,
  logged with the reason, and written to `--rejects rejects.jsonl` with the raw
  values and errors. Nothing is dropped silently.

**"Site changed" detection** ([health.py](src/resilient_scraper/health.py))
- After the crawl, the run is marked unhealthy if any of these crosses the
  site's `HealthPolicy` threshold: share of invalid items, share of items where
  a field came back empty, share of failed pages, or fewer items than expected.
- An unhealthy run prints an alert to stdout, POSTs to `--webhook URL` if set
  (the payload has a `text` field, so Slack and Mattermost incoming webhooks
  work as-is), and exits with code 3, so cron, CI and orchestrators see a
  failure.

```
ALERT: books looks broken, the site may have changed
  - 1000 of 1000 items failed validation (100.0%, limit 2%)
  - field 'price' empty in 100.0% of items (limit 5%)
```

**Deduplication across runs** ([dedup.py](src/resilient_scraper/dedup.py))
- A SQLite file (`--state`, default `.resilient-scraper/state.db`) stores a
  content hash per item key. Items are classified as new, updated or unchanged,
  and only new and updated ones are exported (`--all` exports everything).
- State is committed only after the export finished, so a crashed run doesn't
  mark items as seen that never reached the output.

**Output**
- `--out books.jsonl` or `--out books.csv`: written to a temp file and renamed
  into place on success, so readers never see a half-written file.
- `--out -`: JSON Lines on stdout.
- `--out postgresql://user:pass@host/db`: upserts into a `scraped_items` table
  (`site`, `key`, `data jsonb`, `first_seen`, `last_seen`). Needs the extra:
  `pip install 'resilient-scraper[postgres]'`.
- `--report report.json` writes the run stats and health report for monitoring.

Exit codes: `0` healthy, `1` the run failed (bad config, crash), `3` the run
finished but is unhealthy.

## Running on a schedule

Cron, with the Docker image:

```sh
docker build -t resilient-scraper .
```

```cron
# m  h  dom mon dow
17   3  *   *   *    docker run --rm -v /var/lib/scraper:/data -e RESILIENT_SCRAPER_WEBHOOK=https://hooks.slack.com/... resilient-scraper run examples/books.py --out /data/books-$(date +\%F).jsonl --state /data/state.db >> /var/log/scraper.log 2>&1
```

GitHub Actions: copy [examples/scheduled-scrape.yml](examples/scheduled-scrape.yml)
into `.github/workflows/`. It runs nightly, keeps the dedup database in the
Actions cache between runs, uploads the output as an artifact, and fails the job
(which emails you) when the run is unhealthy.

```yaml
on:
  schedule:
    - cron: "17 3 * * *"
  workflow_dispatch:
```

## Limitations

- No JavaScript rendering. For client-rendered sites, look for the JSON API the
  page calls first; otherwise fetch with Playwright and pass the HTML to `parse`.
- No CAPTCHA solving or anti-bot evasion. Proxies are rotated, not scored or
  retired when they go bad.
- One process with an in-memory queue. An interrupted run starts over from
  `start_urls` next time (dedup keeps it from re-exporting). For millions of
  pages, put the queue in Redis or SQS and run several workers.
- Health thresholds are fixed per site. They don't compare against previous
  runs (for example, "40% fewer items than yesterday").
- The Postgres exporter stores items as JSONB. Typed tables are up to you.

## Responsible use

Scrape only what you're allowed to. Read the site's terms of service, keep
request rates low, and be careful with personal data (GDPR and similar laws
apply to scraped data too). This tool checks robots.txt and sends an
identifying User-Agent by default; `--ignore-robots` exists for sites you own
or have permission to crawl. books.toscrape.com is a public sandbox built for
scraping practice.

## Development

```sh
uv sync
uv run pytest              # no network: tests use recorded HTML and a mocked transport
uv run ruff check . && uv run ruff format --check .
```

## About

I'm Yuval Shavit, a freelance backend engineer: previously IDF Unit 8200, then
founding engineer at Oligo and LayerX (acquired by Akamai), and before that
Rookout. I've built a high-load SERP API and social media data collection at
scale. This repo is the skeleton I start client scrapers from.

## License

MIT
