"""Restamp and the calendar check: stored EIA/COT rows must agree with the CURRENT calendar files.

Each test is one way a row could end up public too early, or trusted when it shouldn't be."""

from datetime import UTC, date, datetime, timedelta

import pytest

from ingest import calendar, cli, config, db
from ingest.models import EvidenceRow

pytestmark = pytest.mark.db

WEEK = date(2026, 2, 27)  # EIA week ending Friday: public Wed 2026-03-04 10:30 ET
TUESDAY = date(2026, 2, 24)  # COT as-of: public Fri 2026-02-27 15:30 ET
UNVERIFIED = "release_calendar_rule_unverified"


def row(source, period, available_at=None, basis=None, payload=None):
    e = None if available_at and basis else calendar.entry(db.CALENDAR_OF[source], period)
    return EvidenceRow(
        evidence_id=f"{source}:T:{period}",
        source=source,
        series_id="T",
        period_start=period,
        period_end=period,
        value=1.0,
        available_at=available_at or e.available_at,
        available_at_basis=basis or e.basis,
        payload=payload or {},
    )


def stored(conn, source, period):
    return conn.execute(
        "SELECT available_at, available_at_basis FROM evidence WHERE evidence_id = %s",
        (f"{source}:T:{period}",),
    ).fetchone()


def kinds(conn):
    return [r[0] for r in conn.execute("SELECT kind FROM revisions_seen ORDER BY id")]


@pytest.fixture
def files(monkeypatch):
    """Replace one calendar file's overrides, as if the owner had edited it."""
    real, changed = config.load, {}

    def set_overrides(source, items):
        name = calendar.OVERRIDE_FILES[source]
        changed[name] = {**real(name), "overrides": items}
        calendar.overrides.cache_clear()

    monkeypatch.setattr(config, "load", lambda name: changed.get(name) or real(name))
    calendar.overrides.cache_clear()
    yield set_overrides
    calendar.overrides.cache_clear()


@pytest.fixture
def untimeable(monkeypatch):
    """Make the calendar unable to time one period, whatever the reason."""
    real = calendar.entry

    def refuse(period):
        def entry(source, p):
            if p == period:
                raise calendar.UntimeablePeriod(f"{source} {p}")
            return real(source, p)

        monkeypatch.setattr(calendar, "entry", entry)

    return refuse


@pytest.mark.parametrize(("source", "period"), [("eia", WEEK), ("cftc", TUESDAY)])
def test_rows_that_match_the_files_pass(conn, source, period):
    db.insert_evidence(conn, [row(source, period)])
    db.restamp(conn)
    assert db.check_calendar(conn) == db.CalendarCheck()
    assert db.check_calendar(conn).ok


@pytest.mark.parametrize(
    ("source", "period", "actual_et"),
    [("eia", WEEK, "2026-03-05 17:00"), ("cftc", TUESDAY, "2026-03-20 15:30")],
)
def test_new_override_is_noticed_before_it_is_applied_then_fixed(
    conn, files, source, period, actual_et
):
    db.insert_evidence(conn, [row(source, period)])
    db.restamp(conn)
    files(db.CALENDAR_OF[source], [{"period": period, "actual_et": actual_et, "note": "late"}])
    check = db.check_calendar(conn)  # file edited, `ingest calendar` not run yet
    assert (check.early, check.stale, check.ok) == (1, 1, False)

    assert db.restamp(conn).times_moved_later == 1
    assert db.check_calendar(conn).ok
    assert stored(conn, source, period)[1] == "release_calendar_override"
    assert conn.execute("SELECT payload_json FROM evidence").fetchone()[0] == {
        "release_note": "late"
    }


def test_missing_calendar_entry_is_counted_and_fixed(conn):
    db.insert_evidence(conn, [row("eia", WEEK)])
    assert db.check_calendar(conn) == db.CalendarCheck(missing=1)
    db.restamp(conn)
    assert db.check_calendar(conn).ok


@pytest.mark.parametrize(("source", "period"), [("eia", WEEK), ("cftc", TUESDAY)])
def test_untimeable_row_keeps_time_loses_trust_and_stale_entry(conn, untimeable, source, period):
    good = row(source, period)
    other = row("eia", WEEK - timedelta(days=7))
    db.insert_evidence(conn, [good, other])
    db.restamp(conn)

    untimeable(period)
    check = db.check_calendar(conn)  # before: trusted label and a dead calendar entry
    assert (check.stale, check.overtrusted, check.untimeable) == (1, 1, 1)
    assert not check.ok

    assert db.restamp(conn).untimeable == 1
    assert stored(conn, source, period) == (good.available_at, UNVERIFIED)
    assert stored(conn, "eia", other.period_end)[1] == "release_calendar_rule"  # untouched
    left = [r[0] for r in conn.execute("SELECT period FROM release_calendar")]
    assert left == [other.period_end]
    assert db.check_calendar(conn) == db.CalendarCheck(untimeable=1)  # known, labelled: OK
    assert db.check_calendar(conn).ok

    db.restamp(conn)
    assert kinds(conn) == ["basis_relabelled"]  # logged once, not on every run


def test_row_that_becomes_timeable_again_regains_its_label(conn, untimeable, monkeypatch):
    real = calendar.entry
    db.insert_evidence(conn, [row("eia", WEEK)])
    untimeable(WEEK)
    db.restamp(conn)
    monkeypatch.setattr(calendar, "entry", real)
    db.restamp(conn)
    assert stored(conn, "eia", WEEK)[1] == "release_calendar_rule"
    assert db.check_calendar(conn).ok


def test_label_more_trusted_than_the_calendar_is_counted_and_fixed(conn):
    old = date(2022, 6, 17)  # before the rule was verified
    e = calendar.entry("eia_wpsr", old)
    db.insert_evidence(conn, [row("eia", old, e.available_at, "release_calendar_rule")])
    db.upsert_calendar(conn, [e])
    assert db.check_calendar(conn) == db.CalendarCheck(overtrusted=1)
    db.restamp(conn)
    assert stored(conn, "eia", old)[1] == UNVERIFIED
    assert db.check_calendar(conn).ok


BAD = [{"period": "2026-02-27", "actual_et": "2026-03-05 12:00", "note": "quoted date"}]


def test_broken_calendar_file_aborts_and_changes_nothing(conn, files):
    db.insert_evidence(conn, [row("eia", WEEK), row("cftc", TUESDAY)])
    db.restamp(conn)
    before = conn.execute("SELECT * FROM evidence ORDER BY 1").fetchall()
    cal = conn.execute("SELECT * FROM release_calendar ORDER BY 1").fetchall()

    files("eia_wpsr", BAD)
    with pytest.raises(ValueError, match="unquoted date"):
        db.restamp(conn)
    conn.rollback()
    assert conn.execute("SELECT * FROM evidence ORDER BY 1").fetchall() == before
    assert conn.execute("SELECT * FROM release_calendar ORDER BY 1").fetchall() == cal
    assert kinds(conn) == []


def test_load_refuses_a_broken_calendar_before_fetching_anything(conn, files, monkeypatch):
    # The date range contains no Friday, so nothing else would open the broken EIA file.
    from ingest.sources import fred

    monkeypatch.setattr(fred, "load", lambda *a: pytest.fail("fetched before validating"))
    files("eia_wpsr", BAD)
    with pytest.raises(ValueError, match="unquoted date"):
        cli.cmd_load(conn, "fred", date(2026, 12, 21), date(2026, 12, 23))


def test_calendar_and_rows_change_together_or_not_at_all(conn, files, monkeypatch):
    db.insert_evidence(conn, [row("eia", WEEK)])
    db.restamp(conn)
    files("eia_wpsr", [{"period": WEEK, "actual_et": "2026-03-05 17:00", "note": "late"}])

    def crash(*a, **k):
        raise RuntimeError("crash halfway")

    monkeypatch.setattr(db, "_reconcile", crash)
    with pytest.raises(RuntimeError):
        cli.update_calendar(conn, WEEK, WEEK)
    conn.rollback()
    basis = conn.execute("SELECT basis FROM release_calendar").fetchone()[0]
    assert basis == "release_calendar_rule"  # the calendar change was rolled back too


def test_ignored_earlier_time_is_logged_once_however_often_restamp_runs(conn):
    late = datetime(2026, 3, 10, 17, 0, tzinfo=UTC)
    db.insert_evidence(
        conn, [row("eia", WEEK, late, "release_calendar_rule", {"release_note": "why late"})]
    )
    for _ in range(3):
        assert db.restamp(conn).earlier_ignored == 1
    assert kinds(conn) == ["time_earlier_ignored"]
    # The stored time stays, so the note explaining it stays too.
    assert conn.execute("SELECT payload_json FROM evidence").fetchone()[0] == {
        "release_note": "why late"
    }


def test_row_stored_later_than_the_files_is_reported(conn, files):
    """The visible sign of an override lost from the file. Safe (late), so a note, not a failure."""
    files("eia_wpsr", [{"period": WEEK, "actual_et": "2026-03-05 17:00", "note": "late"}])
    db.insert_evidence(conn, [row("eia", WEEK)])
    db.restamp(conn)
    files("eia_wpsr", [])
    db.restamp(conn)
    check = db.check_calendar(conn)
    assert (check.later, check.ok) == (1, True)
    assert any("LATER" in line for line in cli.calendar_lines(check))


@pytest.mark.parametrize("problem", ["early", "overtrusted", "missing", "stale"])
def test_each_problem_alone_fails_the_check_and_is_named(problem):
    check = db.CalendarCheck(**{problem: 1})
    assert not check.ok
    lines = cli.calendar_lines(check)
    assert "PROBLEMS" in lines[0] and len(lines) == 2


def test_check_and_restamp_raise_on_a_broken_file(conn, files):
    files("eia_wpsr", BAD)
    with pytest.raises(ValueError, match="unquoted date"):
        db.restamp(conn)  # even with no stored EIA rows
    conn.rollback()
    calendar.overrides.cache_clear()
    files("eia_wpsr", [])
    db.insert_evidence(conn, [row("eia", WEEK)])
    files("eia_wpsr", BAD)
    with pytest.raises(ValueError, match="unquoted date"):
        db.check_calendar(conn)


def test_log_keeps_every_change_and_drops_only_immediate_repeats(conn):
    def see(value):
        db.insert_evidence(conn, [row("eia", WEEK).model_copy(update={"value": value})])

    for v in (1.0, 2.0, 2.0, 3.0, 2.0):  # first is stored; then B, B, C, B
        see(v)
    seen = [r[0] for r in conn.execute("SELECT seen_value FROM revisions_seen ORDER BY id")]
    assert seen == [2.0, 3.0, 2.0]


def test_every_calendar_source_has_a_rule_and_a_file():
    assert set(db.CALENDAR_OF.values()) == set(calendar.RULES) == set(calendar.OVERRIDE_FILES)
