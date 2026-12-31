"""Loader parse rules on small SYNTHETIC payloads (made-up numbers; no real data in git).

(d) ALFRED returns the first-release value, never the revised one."""

from datetime import UTC, date, datetime

import pytest

from ingest import calendar, cli, db
from ingest.sources import alfred, cot, eia, fred
from ingest.timeutil import et_to_utc

# --- (d) ALFRED first release -----------------------------------------------------------------

# One CPI month printed three times: first release, then two revisions. Values are fake.
CPI_VINTAGES = [
    {"realtime_start": "2026-02-11", "realtime_end": "2026-03-10", "date": "2026-01-01",
     "value": "300.0"},
    {"realtime_start": "2026-03-11", "realtime_end": "2026-04-09", "date": "2026-01-01",
     "value": "300.5"},
    {"realtime_start": "2026-04-10", "realtime_end": "9999-12-31", "date": "2026-01-01",
     "value": "301.0"},
    # A month whose first vintage was missing (".") before a real value appeared.
    {"realtime_start": "2026-03-01", "realtime_end": "2026-03-10", "date": "2026-02-01",
     "value": "."},
    {"realtime_start": "2026-03-11", "realtime_end": "9999-12-31", "date": "2026-02-01",
     "value": "302.0"},
]  # fmt: skip


def test_alfred_keeps_first_release_not_revised():
    rows = {r.period_start: r for r in alfred.parse("CPIAUCSL", CPI_VINTAGES)}
    jan = rows[date(2026, 1, 1)]
    assert jan.value == 300.0  # first print; 300.5 and 301.0 never appear
    assert jan.available_at == datetime(2026, 2, 11, 13, 30, tzinfo=UTC)  # 08:30 EST
    assert jan.available_at_basis == "alfred_vintage_release_time"
    assert jan.period_end == date(2026, 1, 31)
    assert jan.payload["distinct_values_seen"] == 3
    assert jan.evidence_id == "alfred:CPIAUCSL:2026-01-01"


def test_alfred_vintage_order_does_not_matter():
    rows = alfred.parse("CPIAUCSL", list(reversed(CPI_VINTAGES)))
    assert {r.period_start: r.value for r in rows}[date(2026, 1, 1)] == 300.0


def test_alfred_missing_first_vintage_uses_first_real_value():
    rows = {r.period_start: r for r in alfred.parse("CPIAUCSL", CPI_VINTAGES)}
    feb = rows[date(2026, 2, 1)]
    assert feb.value == 302.0
    assert feb.available_at == datetime(2026, 3, 11, 12, 30, tzinfo=UTC)  # 08:30 EDT


def test_alfred_weekly_claims_period():
    obs = [{"realtime_start": "2026-03-05", "realtime_end": "9999-12-31", "date": "2026-02-28",
            "value": "200000"}]  # fmt: skip
    (row,) = alfred.parse("ICSA", obs)
    assert (row.period_start, row.period_end) == (date(2026, 2, 22), date(2026, 2, 28))


def test_alfred_forward_dated_vintage_clamped_later_never_earlier():
    # Recorded before the week it describes was over: stamped at the period, not before it.
    obs = [{"realtime_start": "2026-03-18", "realtime_end": "9999-12-31", "date": "2026-03-21",
            "value": "200000"}]  # fmt: skip
    (row,) = alfred.parse("ICSA", obs)
    assert row.available_at == datetime(2026, 3, 21, 4, 0, tzinfo=UTC)  # 00:00 EDT on Mar 21


# --- FRED prices: market time --------------------------------------------------------------


def test_fred_price_market_time_and_holiday_skipped():
    payload = {"observations": [
        {"date": "2026-03-04", "value": "70.00"},
        {"date": "2026-04-03", "value": "."},  # no trade (Good Friday): skipped
    ]}  # fmt: skip
    (row,) = fred.parse("DCOILWTICO", payload)
    assert row.available_at == row.market_time == datetime(2026, 3, 4, 19, 30, tzinfo=UTC)


def test_fred_sp500_close_is_after_window():
    (row,) = fred.parse("SP500", {"observations": [{"date": "2026-03-04", "value": "6000"}]})
    assert row.available_at == datetime(2026, 3, 4, 21, 0, tzinfo=UTC)  # 16:00 EST


# --- EIA and COT stamp from the calendar ---------------------------------------------------


def test_eia_rows_stamped_from_calendar():
    data = [{"period": "2026-02-27", "value": "400000", "units": "MBBL"}]
    (row,) = eia.parse("WCESTUS1", data)
    assert row.available_at == datetime(2026, 3, 4, 15, 30, tzinfo=UTC)
    assert (row.period_start, row.period_end) == (date(2026, 2, 21), date(2026, 2, 27))
    assert row.available_at_basis == "release_calendar_rule"


def test_cot_rows_stamped_and_unknown_dates_refused():
    rec = {
        "cftc_contract_market_code": "067651",
        "m_money_positions_long_all": "300",
        "m_money_positions_short_all": "100",
        "swap__positions_short_all": "5",
        ":created_at": "2026-02-27T20:30:58.000Z",
    }
    rows, refused, doubted = cot.parse([
        {**rec, "report_date_as_yyyy_mm_dd": "2026-02-24T00:00:00.000"},
        {**rec, "report_date_as_yyyy_mm_dd": "2026-02-26T00:00:00.000"},  # Thursday: refused
        {**rec, "cftc_contract_market_code": "999999",
         "report_date_as_yyyy_mm_dd": "2026-02-24T00:00:00.000"},  # other market: ignored
    ])  # fmt: skip
    (row,) = rows
    assert row.available_at == datetime(2026, 2, 27, 20, 30, tzinfo=UTC)
    assert row.value == 200.0  # managed money net long
    assert row.payload["swap_short"] == 5.0
    assert len(refused) == 1 and refused[0].startswith("2026-02-26")
    assert doubted == {}  # no calendar date to doubt


# --- COT: our calendar against CFTC's own creation date -------------------------------------


def cot_rec(created, as_of="2026-02-24"):  # the calendar says Fri 2026-02-27 15:30 ET
    return {
        "cftc_contract_market_code": "067651",
        "report_date_as_yyyy_mm_dd": f"{as_of}T00:00:00.000",
        "m_money_positions_long_all": "300",
        "m_money_positions_short_all": "100",
        ":created_at": created,
    }


@pytest.mark.parametrize(
    ("created", "why"),
    [
        ("2026-03-02T20:30:46.000Z", "created this row on 2026-03-02"),  # later than we say
        ("2026-02-26T20:30:46.000Z", "created this row on 2026-02-26"),
        ("2026-02-28T05:30:00.000Z", "created this row on 2026-02-28"),  # 00:30 ET on Saturday
        (None, "no creation date"),
    ],
)
def test_cot_row_that_cftc_contradicts_is_refused(created, why):
    rows, refused, doubted = cot.parse([cot_rec(created)])
    assert rows == []
    assert why in refused[0]
    assert list(doubted) == ["cftc:067651:2026-02-24"]


def test_cot_check_would_have_caught_the_report_that_was_two_days_early(monkeypatch):
    """The 2025-12-23 report: our calendar said 29 December, CFTC published on the 31st."""
    wrong = {date(2025, 12, 23): (et_to_utc(date(2025, 12, 29), "15:30"), "the old entry")}
    created = cot_rec("2025-12-31T20:30:46.000Z", as_of="2025-12-23")
    assert cot.parse([created])[1:] == ([], {})  # today's calendar agrees with CFTC
    monkeypatch.setattr(calendar, "overrides", lambda source: wrong)
    rows, refused, _ = cot.parse([created])
    assert rows == [] and "2025-12-31" in refused[0] and "2025-12-29" in refused[0]


def test_cot_creation_date_is_compared_in_new_york_time():
    rows, refused, _ = cot.parse([cot_rec("2026-02-28T01:00:00.000Z")])  # still Friday there
    assert (len(rows), refused) == (1, [])


def test_cot_rows_from_before_2025_are_exempt():
    """CFTC loaded its history in one go in 2022, so the date says nothing about the release."""
    for created in ("2022-08-01T18:54:48.615Z", None):
        rows, refused, doubted = cot.parse([cot_rec(created, as_of="2021-03-02")])
        assert (len(rows), refused, doubted) == (1, [], {})


def test_cot_asks_for_the_creation_date_and_every_other_field(monkeypatch):
    asked = {}
    monkeypatch.setattr(cot, "get_json", lambda url, params: asked.update(params) or [])
    cot.fetch(date(2026, 2, 24), date(2026, 2, 24))
    assert asked["$select"] == "*,:created_at"  # CFTC's API refuses ":created_at,*"


def test_load_takes_the_trusted_label_from_a_stored_cot_row(conn, monkeypatch, capsys):
    """Through `ingest load cot`, whose last step (restamp) must not hand the label back."""
    day = date(2026, 2, 24)
    friday = datetime(2026, 2, 27, 20, 30, tzinfo=UTC)

    def load(created):
        monkeypatch.setattr(cot, "fetch", lambda start, end: [cot_rec(created)])
        cli.cmd_load(conn, "cot", day, day)
        return conn.execute("SELECT available_at, available_at_basis FROM evidence").fetchall()

    assert load("2026-03-02T20:30:46.000Z") == []  # contradicted and new: refused
    good = [(friday, "release_calendar_rule")]
    doubtful = [(friday, "release_calendar_rule_unverified")]
    assert load("2026-02-27T20:30:46.000Z") == good
    capsys.readouterr()

    assert load("2026-03-02T20:30:46.000Z") == doubtful  # the time stays
    assert "REFUSED" in capsys.readouterr().out
    db.restamp(conn)  # `ingest calendar` must not hand it back either
    assert load("2026-03-02T20:30:46.000Z") == doubtful
    kinds = [r[0] for r in conn.execute("SELECT kind FROM revisions_seen")]
    assert kinds == ["basis_relabelled"]  # logged once, not on every run
    assert db.check_calendar(conn).ok
    conn.execute("UPDATE evidence SET available_at_basis = 'release_calendar_rule'")
    assert db.check_calendar(conn).overtrusted == 1

    assert load("2026-02-27T20:30:46.000Z") == good  # CFTC agrees again: trusted again


def test_doubted_cot_row_loses_its_label_together_with_the_reason(conn):
    """Not only at the restamp: a crash in between would leave a row we doubt looking trusted."""
    rows, _, _ = cot.parse([cot_rec("2026-02-27T20:30:46.000Z")])
    db.insert_cot(conn, rows, {})
    assert db.insert_cot(conn, [], {rows[0].evidence_id: "why"}).relabelled == 1
    assert conn.execute(
        "SELECT available_at_basis, payload_json->>'release_doubt' FROM evidence"
    ).fetchone() == ("release_calendar_rule_unverified", "why")
