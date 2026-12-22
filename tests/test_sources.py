"""Loader parse rules on small SYNTHETIC payloads (made-up numbers; no real data in git).

(d) ALFRED returns the first-release value, never the revised one."""

from datetime import UTC, date, datetime

from ingest.sources import alfred, cot, eia, fred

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
    # A target rate effective tomorrow but recorded today: stamped at the period, not before it.
    obs = [{"realtime_start": "2026-03-18", "realtime_end": "9999-12-31", "date": "2026-03-19",
            "value": "4.0"}]  # fmt: skip
    (row,) = alfred.parse("DFEDTARU", obs)
    assert row.available_at == datetime(2026, 3, 19, 4, 0, tzinfo=UTC)  # 00:00 EDT on Mar 19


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
    }
    rows, refused = cot.parse([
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
