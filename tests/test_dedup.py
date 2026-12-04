"""Deduplication across runs."""

from helpers import CATALOGUE, make_fetcher, serve

from resilient_scraper import DedupStore, Runner
from resilient_scraper.dedup import Status
from resilient_scraper.exporters import JsonlExporter


def test_new_unchanged_updated():
    store = DedupStore()
    assert store.check("books", "k1", "hash-a") is Status.NEW
    assert store.check("books", "k1", "hash-a") is Status.UNCHANGED
    assert store.check("books", "k1", "hash-b") is Status.UPDATED
    assert store.check("other-site", "k1", "hash-b") is Status.NEW


def test_state_survives_restarts_only_after_commit(tmp_path):
    path = tmp_path / "state.db"
    store = DedupStore(path)
    store.check("books", "k1", "a")
    store.commit()
    store.check("books", "k2", "a")
    store.rollback()
    store.close()

    reopened = DedupStore(path)
    assert reopened.count("books") == 1
    assert reopened.check("books", "k1", "a") is Status.UNCHANGED


async def run_once(site, pages, tmp_path, state, name, **kwargs):
    out = tmp_path / name
    dedup = DedupStore(state)
    try:
        async with make_fetcher(serve(pages)) as fetcher:
            runner = Runner(
                site, fetcher=fetcher, exporter=JsonlExporter(out), dedup=dedup, **kwargs
            )
            report = await runner.run()
    finally:
        dedup.close()
    return report, out.read_text().splitlines()


async def test_second_run_exports_only_new_or_changed_items(books_site, books_pages, tmp_path):
    state = tmp_path / "state.db"

    first, rows = await run_once(books_site, books_pages, tmp_path, state, "1.jsonl")
    assert (first.stats.items_new, len(rows)) == (60, 60)

    second, rows = await run_once(books_site, books_pages, tmp_path, state, "2.jsonl")
    assert (second.stats.items_unchanged, len(rows)) == (60, 0)
    assert second.healthy

    # One price changes between runs.
    page = books_pages[CATALOGUE + "page-1.html"]
    books_pages[CATALOGUE + "page-1.html"] = page.replace("£51.77", "£45.00", 1)
    third, rows = await run_once(books_site, books_pages, tmp_path, state, "3.jsonl")
    assert (third.stats.items_updated, third.stats.items_unchanged) == (1, 59)
    assert len(rows) == 1 and '"price": "45.00"' in rows[0]


async def test_export_all_ignores_previous_runs(books_site, books_pages, tmp_path):
    state = tmp_path / "state.db"
    await run_once(books_site, books_pages, tmp_path, state, "1.jsonl")
    report, rows = await run_once(
        books_site, books_pages, tmp_path, state, "2.jsonl", export_all=True
    )
    assert report.stats.items_unchanged == 60
    assert len(rows) == 60


async def test_duplicates_within_one_run_are_exported_once(books_site, books_pages, tmp_path):
    # Page 3 lists the same books as page 1 (think: a "featured" listing).
    books_pages[CATALOGUE + "page-3.html"] = books_pages[CATALOGUE + "page-1.html"].replace(
        'href="page-2.html"', ""
    )
    report, rows = await run_once(
        books_site, books_pages, tmp_path, tmp_path / "s.db", "out.jsonl", export_all=True
    )
    assert report.stats.items_valid == 60
    assert len(rows) == 40
