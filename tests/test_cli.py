import json

import pytest
from helpers import ROOT, make_fetcher, serve

from resilient_scraper import cli
from resilient_scraper.loader import load_site

BOOKS = str(ROOT / "examples" / "books.py")


@pytest.fixture
def offline(monkeypatch, books_pages):
    """Route the CLI's fetcher to the recorded pages instead of the network."""

    def install(pages=books_pages):
        monkeypatch.setattr(cli, "build_fetcher", lambda args: make_fetcher(serve(pages)))

    install()
    return install


def test_run_writes_output_report_and_state(offline, tmp_path, capsys):
    out, report, state = tmp_path / "books.jsonl", tmp_path / "report.json", tmp_path / "s.db"
    argv = ["run", BOOKS, "--out", str(out), "--state", str(state), "--report", str(report)]

    assert cli.main(argv) == cli.EXIT_OK
    assert len(out.read_text().splitlines()) == 60
    assert json.loads(report.read_text())["stats"]["items_valid"] == 60
    assert "books: HEALTHY" in capsys.readouterr().err

    # Same pages again: nothing new to export.
    assert cli.main(argv) == cli.EXIT_OK
    assert out.read_text() == ""


def test_csv_output(offline, tmp_path):
    out = tmp_path / "books.csv"
    assert cli.main(["run", BOOKS, "-o", str(out), "--state", str(tmp_path / "s.db")]) == 0
    lines = out.read_text().splitlines()
    assert lines[0] == "title,price,currency,rating,availability,url"
    assert len(lines) == 61


def test_unhealthy_run_exits_3_and_alerts_on_stdout(offline, books_pages, tmp_path, capsys):
    offline({url: html.replace("star-rating", "stars") for url, html in books_pages.items()})
    argv = ["run", BOOKS, "-o", str(tmp_path / "o.jsonl"), "--state", str(tmp_path / "s.db")]

    assert cli.main(argv) == cli.EXIT_UNHEALTHY
    captured = capsys.readouterr()
    assert "ALERT: books looks broken" in captured.out
    assert "field 'rating' empty in 100.0%" in captured.out


def test_bad_site_module_exits_1(tmp_path, capsys):
    bad = tmp_path / "bad.py"
    bad.write_text("x = 1\n")
    assert cli.main(["run", str(bad), "-o", str(tmp_path / "o.jsonl")]) == cli.EXIT_ERROR


def test_loader_accepts_a_site_instance_and_rejects_ambiguity(tmp_path):
    common = (
        "from pydantic import BaseModel\n"
        "from resilient_scraper import Site\n"
        "class Item(BaseModel):\n    name: str\n"
    )
    one = tmp_path / "one.py"
    one.write_text(common + "class A(Site):\n    name = 'a'\n    item_model = Item\nsite = A()\n")
    assert load_site(one).name == "a"

    two = tmp_path / "two.py"
    two.write_text(common + "class A(Site):\n    pass\nclass B(Site):\n    pass\n")
    with pytest.raises(ImportError, match="exactly one Site subclass"):
        load_site(two)


def test_read_proxies(tmp_path):
    path = tmp_path / "proxies.txt"
    path.write_text("# residential pool\nhttp://u:p@proxy1:8000\n\n  http://proxy2:8000  \n")
    assert cli.read_proxies(str(path)) == ["http://u:p@proxy1:8000", "http://proxy2:8000"]
