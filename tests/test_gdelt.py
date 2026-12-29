"""GDELT loader: oil filter, time-stamping, byte caps and the query log. Headlines are invented."""

from datetime import UTC, date, datetime

import pytest

from ingest import db
from ingest.news import filter as oil_filter
from ingest.sources import gdelt

DAY = date(2025, 8, 6)
LATER = datetime(2025, 9, 1, tzinfo=UTC)


def rec(id="20250806143000-1", stamp=20250806143000, title="Oil prices slip", themes="", **kw):
    return {"id": id, "stamp": stamp, "outlet": "example.com", "url": "https://example.com/a",
            "title": title, "themes": themes, "tone": "-1.5,2,3", **kw}  # fmt: skip


class FakeJob:
    def __init__(self, rows, size, billed=None, error=None):
        self.rows, self.total_bytes_processed = rows, size
        self.total_bytes_billed = size if billed is None else billed
        self.error = error

    def result(self):
        if self.error:
            raise self.error
        return self.rows


class FakeClient:
    """Stands in for BigQuery: a dry run gives the size, a real run gives rows."""

    def __init__(self, articles=(), batches=96, size=600_000_000, error=None):
        self.articles, self.batches, self.size, self.error = list(articles), batches, size, error
        self.ran = []

    def query(self, sql, job_config):
        if job_config.get("dry_run"):
            return FakeJob([], self.size)
        self.ran.append(job_config)
        rows = [{"batches": self.batches}] if "COUNT(DISTINCT" in sql else self.articles
        return FakeJob(rows, self.size, error=self.error)


def fake_config(params, **kw):
    return {"params": params, **kw}


def load(conn, client, **kw):
    return gdelt.load_day(conn, client, DAY, now=LATER, job_config=fake_config, **kw)


# --- filter ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "themes", "expected"),
    [
        ("Crude oil settles lower", [], "clear_phrase"),
        ("OPEC+ agrees to pump more", [], "clear_phrase"),
        ("New tariff on buyers of Moscow's barrels", ["ECON_OILPRICE"], "word_and_theme"),
        ("Israel strikes targets near Tehran", ["ENV_OIL"], "word_and_theme"),
        ("Israel strikes targets near Tehran", [], None),
        ("Brent the guitarist leaves the band", [], None),
        ("Olive oil wins tasting award", [], None),
        ("Best skincare for dry weather", ["ENV_OIL"], None),
        ("Oil futures climb", [], "clear_phrase"),
        ("Turmoil markets itself", ["ENV_OIL"], None),  # whole words only
    ],
)
def test_oil_filter(title, themes, expected):
    assert oil_filter.matched_by(title, themes) == expected


# --- rows -----------------------------------------------------------------------------------


def test_row_is_timed_by_gdelts_stamp_only():
    (row,) = gdelt.parse([rec(themes="ECON_OILPRICE,10;ENV_OIL,5;ECON_OILPRICE,90")], DAY)
    assert row.available_at == datetime(2025, 8, 6, 14, 30, tzinfo=UTC)
    assert row.available_at_basis == "gdelt_first_seen"
    assert row.payload["themes"] == ["ECON_OILPRICE", "ENV_OIL"]
    assert row.payload["tone"] == -1.5


def test_the_publishers_own_time_is_never_fetched():
    assert "PRECISEPUB" not in gdelt.ARTICLES_SQL + gdelt.BATCHES_SQL


def test_html_codes_in_titles_are_decoded():
    (row,) = gdelt.parse([rec(title="Oil prices&#x2014;what&#39;s  next")], DAY)
    assert row.title == "Oil prices—what's next"


def test_row_stamped_on_another_day_stops_the_load():
    with pytest.raises(ValueError, match="not on 2025-08-06"):
        gdelt.parse([rec(stamp=20250807000000)], DAY)


@pytest.mark.parametrize(
    ("source", "basis"),
    [("gdelt", "release_calendar_rule"), ("eia", "gdelt_first_seen"), ("nhc", "gdelt_first_seen")],
)
def test_news_basis_cannot_be_borrowed(source, basis):
    from ingest.models import EvidenceRow

    with pytest.raises(ValueError, match="can't use basis"):
        EvidenceRow(evidence_id="x", source=source, series_id="s", period_start=DAY,
                    period_end=DAY, value=None, available_at=LATER,
                    available_at_basis=basis)  # fmt: skip


# --- loading, caps, log ---------------------------------------------------------------------


def _log(conn):
    return conn.execute(
        "SELECT purpose, status, bytes_estimated, bytes_billed FROM bigquery_log ORDER BY id"
    ).fetchall()


def test_load_stores_rows_marks_the_day_and_logs_every_query(conn):
    stats, batches = load(conn, FakeClient([rec()], batches=95))
    assert (stats.inserted, batches) == (1, 95)
    assert conn.execute(
        "SELECT rows_kept, batches_seen, filter_version FROM source_loads"
    ).fetchone() == (1, 95, oil_filter.version())
    assert [r[1:] for r in _log(conn)] == [("done", 600_000_000, 600_000_000)] * 2
    assert db.news_day_loaded(conn, "gdelt", DAY, oil_filter.version())


def test_loading_twice_changes_nothing(conn):
    load(conn, FakeClient([rec()]))
    stats, _ = load(conn, FakeClient([rec()]))
    assert (stats.inserted, stats.times_moved_later, stats.value_revisions) == (0, 0, 0)


def test_query_over_the_per_query_cap_is_refused_and_logged(conn):
    client = FakeClient([rec()], size=2_100_000_000)
    with pytest.raises(gdelt.BudgetExceeded, match="cap per query"):
        load(conn, client)
    assert client.ran == []  # never sent for real
    assert [r[1:] for r in _log(conn)] == [("refused", 2_100_000_000, 0)]
    assert not db.news_day_loaded(conn, "gdelt", DAY, oil_filter.version())


def test_monthly_cap_counts_what_was_already_used(conn):
    db.log_bigquery(conn, "earlier", "done", 0, 499_500_000_000)
    with pytest.raises(gdelt.BudgetExceeded, match="monthly cap"):
        load(conn, FakeClient([rec()]))


def test_bigquery_is_told_the_cap_too(conn):
    client = FakeClient([rec()])
    load(conn, client)
    assert {c["maximum_bytes_billed"] for c in client.ran} == {2_000_000_000}


def test_failed_query_is_logged_and_the_day_is_not_marked(conn):
    with pytest.raises(OSError):
        load(conn, FakeClient([rec()], error=OSError("lost")))
    assert _log(conn)[0][1] == "failed"
    assert not db.news_day_loaded(conn, "gdelt", DAY, oil_filter.version())


def test_unfinished_day_is_refused(conn):
    with pytest.raises(ValueError, match="isn't complete"):
        gdelt.load_day(conn, FakeClient(), DAY, now=datetime(2025, 8, 7, 1, 0, tzinfo=UTC),
                       job_config=fake_config)  # fmt: skip


def test_changed_filter_drops_rows_it_no_longer_wants(conn, monkeypatch):
    load(conn, FakeClient([rec(), rec(id="20250806143000-2", title="Crude oil up")]))
    monkeypatch.setattr(oil_filter, "version", lambda: "changed")
    load(conn, FakeClient([rec()]))
    ids = [r[0] for r in conn.execute("SELECT evidence_id FROM evidence")]
    assert ids == ["gdelt:20250806143000-1"]


def test_database_refuses_a_gdelt_row_with_another_basis(conn):
    import psycopg

    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO evidence (evidence_id, source, series_id, period_start, period_end,"
            " available_at, available_at_basis) VALUES ('x', 'gdelt', 'gkg', '2025-08-06',"
            " '2025-08-06', '2025-08-06 18:00Z', 'release_calendar_override')"
        )
    conn.rollback()
