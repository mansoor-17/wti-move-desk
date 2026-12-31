"""Official releases that were due but aren't stored. A hole must never look like "no news"."""

from datetime import UTC, date, datetime, timedelta

import pytest

from ingest import calendar, config, db, missing
from ingest.cli import status_report
from ingest.models import EvidenceRow
from ingest.sources import alfred, eia, fred

pytestmark = pytest.mark.db
NOW = datetime(2026, 6, 1, tzinfo=UTC)


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def lines(conn, as_of, series, now=NOW, since=None):
    """`since` defaults to the series' first stored period, so each test needs only a few rows."""
    since = (
        since
        or conn.execute(
            "SELECT coalesce(min(period_end), '2026-01-01') FROM evidence WHERE series_id = %s",
            (series,),
        ).fetchone()[0]
    )
    return [m for m in missing.releases(conn, as_of, now, since) if m.series_id == series]


def add_eia(conn, *weeks, series="WCESTUS1"):
    db.insert_evidence(conn, eia.parse(series, [{"period": w, "value": "1"} for w in weeks]))


def add_cot(conn, *periods):
    rows = []
    for p in map(date.fromisoformat, periods):
        e = calendar.entry("cftc_cot", p)
        rows.append(
            EvidenceRow(
                evidence_id=f"cftc:test:{p}", source="cftc", series_id=missing.COT_SERIES,
                period_start=p, period_end=p, value=1, available_at=e.available_at,
                available_at_basis=e.basis, title="t", payload={},
            )
        )  # fmt: skip
    db.insert_evidence(conn, rows)


def add_alfred(conn, series, *obs):
    """obs = (observation date, first release date)"""
    freq = config.sources()["alfred_macro"][series]["frequency"]
    rows = []
    for d, released in obs:
        start, end = alfred.period_of(date.fromisoformat(d), freq)
        rows.append(
            EvidenceRow(
                evidence_id=f"alfred:{series}:{d}", source="alfred", series_id=series,
                period_start=start, period_end=end, value=1,
                available_at=datetime.fromisoformat(f"{released}T13:30+00:00"),
                available_at_basis="alfred_vintage_release_time", title="t", payload={},
            )
        )  # fmt: skip
    db.insert_evidence(conn, rows)


# --- EIA ------------------------------------------------------------------------------------


def test_missing_eia_week_is_named(conn):
    add_eia(conn, "2026-02-13", "2026-02-27")
    (m,) = lines(conn, utc(2026, 3, 4, 19, 30), "WCESTUS1")
    assert m.periods == (date(2026, 2, 20),)


def test_eia_week_is_due_only_from_its_release_time(conn):
    add_eia(conn, "2026-02-20")  # the next one is due Wed 4 Mar 10:30 ET = 15:30Z
    assert lines(conn, utc(2026, 3, 4, 15, 29), "WCESTUS1") == []
    (m,) = lines(conn, utc(2026, 3, 4, 15, 30), "WCESTUS1")
    assert m.periods == (date(2026, 2, 27),)


def test_a_release_still_in_the_future_is_not_missing(conn):
    """Status for a day that isn't over yet: as_of is later than the clock on the wall."""
    add_eia(conn, "2026-02-20")
    assert lines(conn, utc(2026, 3, 4, 19, 30), "WCESTUS1", now=utc(2026, 3, 4, 12)) == []


def test_series_never_loaded_is_reported(conn):
    (m,) = lines(conn, utc(2026, 3, 4, 19, 30), "WGTSTUS1")
    assert "nothing loaded" in str(m)


def test_missing_early_history_is_reported(conn):
    """The 5-year baseline needs the old weeks too."""
    add_eia(conn, "2026-02-20", "2026-02-27")
    (m,) = lines(conn, utc(2026, 3, 4, 19, 30), "WCESTUS1", since=date(2026, 2, 7))
    assert m.periods == (date(2026, 2, 13),)


def test_only_later_rows_stored_is_not_none_missing(conn):
    add_eia(conn, "2026-03-06")
    add_alfred(conn, "PAYEMS", ("2026-03-01", "2026-04-03"))
    as_of = utc(2026, 3, 4, 19, 30)
    (m,) = lines(conn, as_of, "WCESTUS1", since=date(2026, 2, 14))
    assert m.periods == (date(2026, 2, 20), date(2026, 2, 27))
    (m,) = lines(conn, as_of, "PAYEMS", since=date(2026, 1, 2))
    assert m.periods == (date(2026, 1, 31), date(2026, 2, 28))


def test_history_starts_where_the_config_says(conn):
    add_eia(conn, "2026-02-27")
    found = missing.releases(conn, utc(2026, 3, 4, 19, 30), NOW)
    (m,) = [m for m in found if m.series_id == "WCESTUS1"]
    assert m.periods[0] == date(2019, 1, 4)


# --- CFTC -----------------------------------------------------------------------------------


def test_missing_cot_week_is_named(conn):
    add_cot(conn, "2026-02-03", "2026-02-17")
    (m,) = lines(conn, utc(2026, 2, 25), missing.COT_SERIES)
    assert m.periods == (date(2026, 2, 10),)


def test_monday_dated_cot_report_counts_for_its_week(conn):
    """2023-07-04 was a Tuesday holiday: CFTC dated the report Monday 3 July."""
    add_cot(conn, "2023-06-27", "2023-07-03", "2023-07-11")
    assert lines(conn, utc(2023, 7, 15), missing.COT_SERIES) == []


def test_missing_monday_dated_report_is_named_once(conn):
    """As-of 2025-11-10 came out on 10 Dec (shutdown): missing from then, not before."""
    weeks = ["2025-11-04", "2025-11-18", "2025-11-25", "2025-12-02"]
    add_cot(conn, *weeks)
    assert lines(conn, utc(2025, 11, 20), missing.COT_SERIES) == []
    (m,) = lines(conn, utc(2025, 12, 10, 21), missing.COT_SERIES)
    assert date(2025, 11, 10) in m.periods and date(2025, 11, 11) not in m.periods


def test_twice_weekly_cot_needs_both_reports(conn):
    add_cot(conn, "2026-12-14", "2026-12-21")
    (m,) = lines(conn, utc(2026, 12, 24), missing.COT_SERIES, now=utc(2026, 12, 24))
    assert m.periods == (date(2026, 12, 16),)


# --- ALFRED ---------------------------------------------------------------------------------


def test_hole_between_two_months_is_named(conn):
    add_alfred(conn, "PAYEMS", ("2026-01-01", "2026-02-11"), ("2026-03-01", "2026-04-03"))
    (m,) = lines(conn, utc(2026, 4, 10), "PAYEMS")
    assert m.periods == (date(2026, 2, 28),)


def test_hole_after_as_of_is_not_this_days_problem(conn):
    add_alfred(conn, "PAYEMS", ("2026-01-01", "2026-02-11"), ("2026-03-01", "2026-04-03"))
    assert lines(conn, utc(2026, 2, 20), "PAYEMS") == []


def test_alfred_hole_says_its_release_date_is_unknown(conn):
    add_alfred(conn, "PAYEMS", ("2026-01-01", "2026-02-11"), ("2026-03-01", "2026-04-03"))
    (m,) = lines(conn, utc(2026, 4, 10), "PAYEMS")
    assert "release date unknown" in str(m)


def test_late_release_is_not_missing_when_it_is_stored(conn):
    """Shutdown: the September 2025 jobs report came out on 20 November."""
    add_alfred(conn, "PAYEMS", ("2025-08-01", "2025-09-05"), ("2025-09-01", "2025-11-20"))
    as_of = utc(2025, 11, 12)
    assert lines(conn, as_of, "PAYEMS") == []
    # An agent on that day must not learn from our database that the report was only late.
    found = missing.releases(conn, as_of, NOW, date(2025, 8, 1), hindsight=False)
    (m,) = [m for m in found if m.series_id == "PAYEMS"]
    assert "nothing new since 2025-09-05" in str(m)


def test_months_that_were_never_published_are_not_missing(conn):
    obs = ("2025-09-01", "2025-11-20"), ("2025-11-01", "2025-12-16")
    add_alfred(conn, "UNRATE", *obs)
    add_alfred(conn, "PAYEMS", *obs)
    as_of = utc(2025, 12, 20)
    assert lines(conn, as_of, "UNRATE") == []
    assert lines(conn, as_of, "PAYEMS")[0].periods == (date(2025, 10, 31),)  # this one exists


@pytest.mark.parametrize(
    ("series", "obs", "limit"),
    [("PAYEMS", "2026-01-01", 45), ("ICSA", "2026-01-31", 10)],
)
def test_nothing_new_for_too_long(conn, series, obs, limit):
    add_alfred(conn, series, (obs, "2026-02-05"))
    last = utc(2026, 2, 5, 13, 30)
    assert lines(conn, last + timedelta(days=limit), series) == []
    (m,) = lines(conn, last + timedelta(days=limit, minutes=1), series)
    assert "nothing new since 2026-02-05" in str(m)


# --- status ---------------------------------------------------------------------------------


def test_status_shows_the_warning(conn):
    add_eia(conn, "2026-02-13", "2026-02-27")
    out = status_report(conn, date(2026, 3, 4))
    (line,) = [x for x in out.splitlines() if "WCESTUS1" in x and "MISSING" in x]
    assert "2026-02-20 and " in line and "2026-02-27" not in line


# --- WTI prices -----------------------------------------------------------------------------


def add_wti(conn, first, last, skip=()):
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    obs = [{"date": str(d), "value": "60"} for d in days if d.weekday() < 5 and d not in skip]
    db.insert_prices(conn, fred.parse(missing.WTI, {"observations": obs}))


def test_missing_price_day_is_named(conn):
    lost = date(2026, 3, 3)
    add_wti(conn, date(2026, 2, 26), date(2026, 3, 5), skip=[lost])
    assert missing.wti_prices(conn, date(2026, 2, 26), date(2026, 3, 5)) == [lost]


def test_both_ends_of_the_range_are_checked(conn):
    add_wti(conn, date(2026, 3, 3), date(2026, 3, 3))
    first, last = date(2026, 3, 2), date(2026, 3, 4)
    assert missing.wti_prices(conn, first, last) == [first, last]


@pytest.mark.parametrize(
    "closed", ["2025-04-18", "2025-11-27", "2025-01-09", "2025-10-13", "2020-11-27"]
)
def test_days_without_trading_or_left_blank_by_fred_are_not_missing(conn, closed):
    """Good Friday, Thanksgiving, a day of mourning, then Columbus Day and the day after
    Thanksgiving in years when FRED had no price."""
    d = date.fromisoformat(closed)
    assert missing.wti_prices(conn, d, d) == []


def test_one_off_exchange_closure_is_not_assumed_blank(conn, monkeypatch):
    """Oil can trade while the stock exchange is shut. FRED decides, through the config list."""
    d = date(2025, 1, 9)
    listed = {**config.sources(), "wti_blank_days": []}
    monkeypatch.setattr(config, "sources", lambda: listed)
    assert missing.wti_prices(conn, d, d) == [d]
    assert missing.wti_prices(conn, date(2026, 7, 3), date(2026, 7, 3)) == []  # "(observed)"


def test_columbus_day_with_a_normal_price_is_expected(conn):
    d = date(2026, 10, 12)
    assert missing.wti_prices(conn, d, d) == [d]


def test_price_is_due_only_from_1430(conn):
    add_wti(conn, date(2026, 3, 2), date(2026, 3, 3))
    since = date(2026, 3, 2)
    assert lines(conn, utc(2026, 3, 4, 19, 29), missing.WTI, since=since) == []
    (m,) = lines(conn, utc(2026, 3, 4, 19, 30), missing.WTI, since=since)
    assert m.periods == (date(2026, 3, 4),)


def test_status_says_the_window_is_wrong(conn):
    lost = date(2026, 3, 3)
    add_wti(conn, date(2026, 2, 26), date(2026, 3, 4), skip=[lost])
    (line,) = [x for x in status_report(conn, date(2026, 3, 4)).splitlines() if "WRONG" in x]
    assert "2026-03-03" in line
    add_wti(conn, lost, lost)
    assert "WRONG" not in status_report(conn, date(2026, 3, 4))
