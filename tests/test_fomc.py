"""Fed decisions: dated by the Fed's statement, valued by ALFRED, and noticed when missing."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import ValidationError

from ingest import calendar, cli, config, db, missing
from ingest.models import FED, EvidenceRow
from ingest.sources import alfred, fomc


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def rates(*pairs, seen=None):
    """ALFRED's daily rows: (day, rate). Each first recorded that day, unless `seen` says when."""
    return [{"date": d, "value": str(v), "realtime_start": seen or d,
             "realtime_end": "9999-12-31"} for d, v in pairs]  # fmt: skip


CUT = rates(("2025-09-17", 4.5), ("2025-09-18", 4.25))
SEPTEMBER = date(2025, 9, 1), date(2025, 9, 30)


def test_a_cut_is_dated_by_the_statement_not_by_the_day_it_took_effect():
    (row,), waiting = fomc.parse(CUT, *SEPTEMBER)
    assert row.available_at == utc(2025, 9, 17, 18, 0) and waiting == []  # 14:00 EDT
    assert row.period_start == row.period_end == date(2025, 9, 17)
    assert (row.value, row.payload["change"], row.payload["effective"]) == (
        4.25, -0.25, "2025-09-18")  # fmt: skip
    assert row.url.endswith("/monetary20250917a.htm")


def test_a_meeting_that_changes_nothing_is_stored_too():
    july = rates(("2025-07-30", 4.5), ("2025-07-31", 4.5))
    (row,), _ = fomc.parse(july, date(2025, 7, 1), date(2025, 7, 31))
    assert (row.value, row.payload["change"]) == (4.5, 0)


def test_emergency_meetings_keep_their_own_time():
    march = rates(("2020-03-03", 1.75), ("2020-03-04", 1.25), ("2020-03-15", 1.25),
                  ("2020-03-16", 0.25))  # fmt: skip
    rows, _ = fomc.parse(march, date(2020, 3, 1), date(2020, 3, 31))
    assert [(r.available_at, r.payload["change"]) for r in rows] == [
        (utc(2020, 3, 3, 15, 0), -0.5),  # 10:00 EST
        (utc(2020, 3, 15, 21, 0), -1.0),  # Sunday, 17:00 EDT
    ]


def test_a_statement_that_disagrees_with_alfred_stores_nothing():
    with pytest.raises(ValueError, match="the statement says 4.25, ALFRED says 4.0"):
        fomc.parse(rates(("2025-09-17", 4.5), ("2025-09-18", 4.0)), *SEPTEMBER)


def test_a_decision_typed_a_day_late_is_not_stored_as_unchanged(monkeypatch):
    listed = calendar.fed_decisions()
    wrong = [replace(d, day=date(2025, 9, 18)) if d.day == date(2025, 9, 17) else d for d in listed]
    monkeypatch.setattr(calendar, "fed_decisions", lambda: tuple(wrong))
    more = rates(("2025-09-19", 4.25))
    with pytest.raises(ValueError, match="the decision before it .2025-07-30. set 4.5"):
        fomc.parse(CUT + more, *SEPTEMBER)


def test_alfreds_first_release_counts_not_a_later_one():
    later = rates(("2025-09-18", 9.0), seen="2026-01-01")
    assert fomc.parse(later + CUT, *SEPTEMBER)[0][0].value == 4.25


def test_a_rate_alfred_does_not_have_yet_is_reported_not_guessed():
    assert fomc.parse(CUT[:1], *SEPTEMBER) == ([], [date(2025, 9, 17)])


def page(day="September 17, 2025", time="2:00 p.m. EDT"):
    return f'<p class="article__time">{day}</p><p class="releaseTime">For release at {time}</p>'


def test_the_feds_page_must_show_our_date_and_time():
    (row,), _ = fomc.parse(CUT, *SEPTEMBER)
    fomc.check_page(row, page())
    times = [page(time=t) for t in ("4:00 p.m. EDT", "2:00 a.m. EDT", "2:30 p.m. EDT")]
    for wrong in (page(day="September 18, 2025"), *times, "<html></html>"):
        with pytest.raises(ValueError, match="its page"):
            fomc.check_page(row, wrong)
    march = rates(("2020-03-03", 1.75), ("2020-03-04", 1.25))
    (early,), _ = fomc.parse(march, date(2020, 3, 1), date(2020, 3, 5))
    fomc.check_page(early, page("March 03, 2020", "10:00 a.m. EST"))


def test_a_page_is_opened_before_storing_and_only_once(conn, monkeypatch):
    opened = []

    def get(url, params):
        opened.append(url)
        return page(time="4:00 p.m. EDT" if len(opened) == 1 else "2:00 p.m. EDT")

    monkeypatch.setattr(alfred, "fetch", lambda s, a, b: CUT if s == "DFEDTARU" else [])
    monkeypatch.setattr(fomc, "get_text", get)
    with pytest.raises(ValueError, match="our file says 14:00 ET"):
        cli.cmd_load(conn, "alfred", *SEPTEMBER)
    assert conn.execute("SELECT count(*) FROM evidence").fetchone() == (0,)
    cli.cmd_load(conn, "alfred", *SEPTEMBER)
    cli.cmd_load(conn, "alfred", *SEPTEMBER)
    assert len(opened) == 2 and opened[0].endswith("monetary20250917a.htm")


def test_a_corrected_mistake_is_gone_even_if_the_load_then_fails(conn, monkeypatch):
    stored(conn, date(2025, 7, 30))
    conn.execute("UPDATE evidence SET evidence_id = 'x', period_start = '2025-07-23',"
                 " period_end = '2025-07-23', available_at = '2025-07-23 18:00Z'")  # fmt: skip
    conn.commit()

    def down(*_):
        raise RuntimeError("archive down")

    monkeypatch.setattr(alfred, "fetch", down)
    with pytest.raises(RuntimeError):
        cli.cmd_load(conn, "alfred", *SEPTEMBER)
    conn.rollback()
    assert conn.execute("SELECT count(*) FROM evidence").fetchone() == (0,)


def test_the_load_says_what_it_could_not_store(conn, monkeypatch, capsys):
    monkeypatch.setattr(fomc, "get_text", lambda url, params: page())
    monkeypatch.setattr(alfred, "fetch", lambda s, a, b: CUT[:1] if s == "DFEDTARU" else [])
    cli.cmd_load(conn, "alfred", *SEPTEMBER)
    assert "NOT STORED YET" in capsys.readouterr().out
    monkeypatch.setattr(alfred, "fetch", lambda s, a, b: CUT if s == "DFEDTARU" else [])
    cli.cmd_load(conn, "alfred", *SEPTEMBER)
    assert conn.execute("SELECT evidence_id FROM evidence").fetchall() == [
        ("alfred:FED_DECISION:2025-09-17",)
    ]


def test_the_last_day_asked_for_still_gets_the_rate_of_the_day_after(monkeypatch):
    def fetch(series, start, end):
        return [o for o in CUT if str(start) <= o["date"] <= str(end)]

    monkeypatch.setattr(alfred, "fetch", fetch)
    monkeypatch.setattr(fomc, "get_text", lambda url, params: page())
    day = date(2025, 9, 17)
    assert len(fomc.load(day, day)[0]) == 1


@pytest.mark.parametrize(
    ("series", "basis"),
    [(FED, "alfred_vintage_release_time"), ("CPIAUCSL", "fomc_statement_time")],
)
def test_only_fed_decisions_use_the_statement_time(conn, series, basis):
    day = date(2025, 9, 17)
    row = dict(evidence_id="x", source="alfred", series_id=series, period_start=day,
               period_end=day, value=1, available_at=utc(2025, 9, 17, 18),
               available_at_basis=basis)  # fmt: skip
    with pytest.raises(ValidationError, match="can't use basis"):
        EvidenceRow(**row)
    with pytest.raises(Exception, match="evidence_fed_basis_check"):  # the database alone
        conn.execute(
            f"INSERT INTO evidence ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})",
            tuple(row.values()),
        )


# --- the calendar file ----------------------------------------------------------------------


def test_the_file_covers_every_meeting():
    """The Fed holds eight a year. In 2020 one was replaced by two emergency ones."""
    days = [d.day for d in calendar.fed_decisions()]
    per_year = {y: sum(d.year == y for d in days) for y in range(2019, 2027)}
    assert per_year == {y: 9 if y == 2020 else 8 for y in range(2019, 2027)}
    assert len(calendar.fed_planned()) == 8


@pytest.fixture
def broken(monkeypatch):
    def use(**change):
        good = {"decisions": [{"date": date(2025, 1, 29), "upper": 4.5}], "planned": []}
        monkeypatch.setattr(config, "load", lambda name: good | change)
        calendar.fed_decisions.cache_clear()
        calendar.fed_planned.cache_clear()

    yield use
    monkeypatch.undo()
    calendar.fed_decisions.cache_clear()
    calendar.fed_planned.cache_clear()


ONE = {"date": date(2025, 1, 29), "upper": 4.5}


@pytest.mark.parametrize(
    "change",
    [
        {"decisions": [ONE | {"date": "2025-01-29"}]},
        {"decisions": [ONE | {"upper": 450.0}]},
        {"planned": [date(2025, 5, 7)]},  # a lost line: March is missing
        {"decisions": [ONE | {"uper": 4.5}]},
        {"decisions": [ONE, ONE]},
        {"planned": [date(2025, 1, 29)]},  # already decided
        {"planned": [date(2025, 5, 7), date(2025, 3, 19)]},
        {"extra": []},
    ],
)
def test_a_typo_in_the_file_stops_the_run(broken, change):
    broken(**change)
    with pytest.raises(ValueError):
        calendar.fed_decisions()
        calendar.fed_planned()


# --- what is missing ------------------------------------------------------------------------


def stored(conn, *days):
    pairs, known = [], calendar.fed_decisions()
    for last, d in zip(known, known[1:], strict=False):
        if d.day in days:
            pairs += [(str(d.day), last.upper), (str(d.day + timedelta(days=1)), d.upper)]
    db.insert_evidence(conn, fomc.parse(rates(*pairs), min(days), max(days))[0])


def fed_missing(conn, as_of, since=date(2025, 7, 1), **more):
    found = missing.releases(conn, as_of, since=since, now=utc(2030, 1, 1), **more)
    return [m for m in found if m.series_id == FED]


def test_a_decision_is_missing_from_the_minute_it_was_due(conn):
    stored(conn, date(2025, 7, 30))
    assert fed_missing(conn, utc(2025, 9, 17, 17, 59)) == []
    (m,) = fed_missing(conn, utc(2025, 9, 17, 18, 0))
    assert m.periods == (date(2025, 9, 17),) and "unknown" not in str(m)
    stored(conn, date(2025, 9, 17))
    assert fed_missing(conn, utc(2025, 9, 17, 18, 0)) == []


def test_a_planned_meeting_that_passed_is_missing(conn):
    stored(conn, date(2026, 12, 9))
    since = date(2026, 12, 1)
    assert fed_missing(conn, utc(2027, 1, 27, 18, 59), since) == []
    (m,) = fed_missing(conn, utc(2027, 1, 27, 19, 0), since)
    assert m.periods == (date(2027, 1, 27),)


def test_silence_is_noticed_once_the_list_of_meetings_runs_out(conn, monkeypatch):
    monkeypatch.setattr(calendar, "fed_planned", lambda: ())
    stored(conn, date(2026, 12, 9))
    since, last = date(2026, 12, 1), utc(2026, 12, 9, 19)
    assert fed_missing(conn, last + timedelta(days=60), since) == []
    (m,) = fed_missing(conn, last + timedelta(days=60, minutes=1), since)
    assert "nothing new since 2026-12-09" in str(m)


def test_status_leaves_out_the_old_daily_rates(conn):
    old = alfred.parse("CPIAUCSL", rates(("2025-09-01", 1)))[0]
    db.insert_evidence(
        conn, [old.model_copy(update={"evidence_id": "old", "series_id": "DFEDTARU"})]
    )
    stored(conn, date(2025, 9, 17))
    out = cli.status_report(conn, date(2025, 9, 18))
    assert "FED_DECISION" in out and "DFEDTARU" not in out


# --- correcting a mistake in the file -------------------------------------------------------


def test_correcting_the_file_reaches_what_is_already_stored(conn):
    """One row was stored under a wrong date, one at a wrong, too-early time."""
    july, september = date(2025, 7, 30), date(2025, 9, 17)
    stored(conn, july, september)
    db.restamp(conn)
    assert db.check_calendar(conn).ok
    conn.execute("UPDATE evidence SET evidence_id = 'alfred:FED_DECISION:2025-07-29',"
                 " period_start = '2025-07-29', period_end = '2025-07-29',"
                 " available_at = '2025-07-29 18:00Z' WHERE period_end = %s", (july,))  # fmt: skip
    conn.execute("UPDATE evidence SET available_at = '2025-09-17 09:00Z' WHERE period_end = %s",
                 (september,))  # fmt: skip
    check = db.check_calendar(conn)
    assert (check.unlisted, check.early, check.ok) == (1, 1, False)
    assert "not in config/calendars/fomc.yaml" in "\n".join(cli.calendar_lines(check))

    stats = db.restamp(conn)
    assert (stats.removed, stats.times_moved_later) == (1, 1)
    rows = conn.execute("SELECT period_end, available_at FROM evidence").fetchall()
    assert rows == [(september, utc(2025, 9, 17, 18, 0))]
    assert db.check_calendar(conn).ok
    kinds = [r[0] for r in conn.execute("SELECT kind FROM revisions_seen ORDER BY kind")]
    assert kinds == ["removed", "time_moved_later"]


def test_a_stored_time_never_gets_earlier(conn):
    stored(conn, date(2025, 9, 17))
    conn.execute("UPDATE evidence SET available_at = '2025-09-17 19:00Z'")
    db.restamp(conn)
    assert conn.execute("SELECT available_at FROM evidence").fetchone()[0].hour == 19
    assert db.check_calendar(conn).later == 1
