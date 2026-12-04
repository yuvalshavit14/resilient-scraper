import csv
import json

import pytest

from resilient_scraper.exporters import CsvExporter, JsonlExporter, open_exporter
from resilient_scraper.exporters.postgres import PostgresExporter

ITEMS = [
    {"title": "Sharp Objects", "price": "47.82", "tags": ["crime", "fiction"]},
    {"title": "Soumission", "price": "50.10", "tags": []},
]


def test_jsonl_appears_only_after_close(tmp_path):
    path = tmp_path / "out" / "items.jsonl"
    exporter = JsonlExporter(path)
    for i, item in enumerate(ITEMS):
        exporter.write(str(i), item)
    assert not path.exists()

    exporter.close()
    assert [json.loads(line) for line in path.read_text().splitlines()] == ITEMS


def test_csv_has_header_and_encodes_nested_values(tmp_path):
    path = tmp_path / "items.csv"
    exporter = CsvExporter(path, ["title", "price", "tags"])
    for i, item in enumerate(ITEMS):
        exporter.write(str(i), item)
    exporter.close()

    rows = list(csv.DictReader(path.open()))
    assert rows[0] == {"title": "Sharp Objects", "price": "47.82", "tags": '["crime", "fiction"]'}
    assert len(rows) == 2


@pytest.mark.parametrize("cls", [JsonlExporter, CsvExporter])
def test_abort_leaves_nothing_behind(tmp_path, cls):
    path = tmp_path / ("items" + (".jsonl" if cls is JsonlExporter else ".csv"))
    exporter = cls(path) if cls is JsonlExporter else cls(path, ["title"])
    exporter.write("0", {"title": "x"})
    exporter.abort()
    assert list(tmp_path.iterdir()) == []


def test_open_exporter_picks_format_from_target(tmp_path):
    kw = {"site": "books", "fieldnames": ["title"]}
    jsonl = open_exporter(str(tmp_path / "a.jsonl"), **kw)
    csv_ = open_exporter(str(tmp_path / "a.csv"), **kw)
    assert isinstance(jsonl, JsonlExporter)
    assert isinstance(csv_, CsvExporter)
    jsonl.abort()
    csv_.abort()
    with pytest.raises(ValueError, match="can't tell output format"):
        open_exporter(str(tmp_path / "a.xlsx"), **kw)


class FakeCursor:
    def __init__(self, log):
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.log.append(("execute", sql))

    def executemany(self, sql, rows):
        self.log.append(("executemany", sql, list(rows)))


class FakeConnection:
    def __init__(self):
        self.log = []

    def cursor(self):
        return FakeCursor(self.log)

    def commit(self):
        self.log.append(("commit",))

    def rollback(self):
        self.log.append(("rollback",))

    def close(self):
        self.log.append(("close",))


def test_postgres_upserts_in_batches_and_commits_on_close():
    conn = FakeConnection()
    exporter = PostgresExporter(conn, site="books", batch_size=2)
    for i in range(3):
        exporter.write(f"k{i}", {"n": i})
    exporter.close()

    kinds = [entry[0] for entry in conn.log]
    assert kinds == ["execute", "executemany", "executemany", "commit", "close"]
    assert "CREATE TABLE IF NOT EXISTS" in conn.log[0][1]
    upsert = conn.log[1][1]
    assert "ON CONFLICT (site, key) DO UPDATE" in upsert
    assert conn.log[1][2] == [("books", "k0", '{"n": 0}'), ("books", "k1", '{"n": 1}')]
    assert conn.log[2][2] == [("books", "k2", '{"n": 2}')]


def test_postgres_abort_rolls_back():
    conn = FakeConnection()
    exporter = PostgresExporter(conn, site="books")
    exporter.write("k", {"n": 1})
    exporter.abort()
    assert [entry[0] for entry in conn.log][-2:] == ["rollback", "close"]


def test_postgres_rejects_unsafe_table_names():
    with pytest.raises(ValueError):
        PostgresExporter(FakeConnection(), site="books", table="items; DROP TABLE x")
