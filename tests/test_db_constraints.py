"""(a) part 2: the database itself refuses rows without available_at, even via raw SQL that
skips the Pydantic models. Needs Postgres (skips locally without it; always runs in CI)."""

import psycopg
import pytest

pytestmark = pytest.mark.db

EVIDENCE_SQL = (
    "INSERT INTO evidence (evidence_id, source, series_id, period_start, period_end, value,"
    " available_at, available_at_basis) VALUES (%s, 'eia', 'T', '2026-02-21', '2026-02-27', 1,"
    " %s, %s)"
)


def test_insert_without_available_at_fails(conn):
    with pytest.raises(psycopg.errors.NotNullViolation):
        conn.execute(EVIDENCE_SQL, ("e1", None, "release_calendar_rule"))


def test_insert_without_basis_fails(conn):
    with pytest.raises(psycopg.errors.NotNullViolation):
        conn.execute(EVIDENCE_SQL, ("e2", "2026-03-04 15:30Z", None))


def test_unknown_basis_fails(conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(EVIDENCE_SQL, ("e3", "2026-03-04 15:30Z", "vibes"))


def test_public_before_period_end_fails(conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(EVIDENCE_SQL, ("e4", "2026-02-26 12:00Z", "release_calendar_rule"))


def test_price_without_available_at_fails(conn):
    with pytest.raises(psycopg.errors.NotNullViolation):
        conn.execute(
            "INSERT INTO prices (series_id, date, value, market_time, available_at_basis)"
            " VALUES ('DCOILWTICO', '2026-03-04', 70, '2026-03-04 19:30Z', 'market_close_rule')"
        )


def test_valid_row_and_first_write_wins(conn):
    from datetime import UTC, date, datetime

    from ingest import db
    from ingest.models import EvidenceRow

    def row(value):
        return EvidenceRow(
            evidence_id="eia:T:2026-02-27",
            source="eia",
            series_id="T",
            period_start=date(2026, 2, 21),
            period_end=date(2026, 2, 27),
            value=value,
            available_at=datetime(2026, 3, 4, 15, 30, tzinfo=UTC),
            available_at_basis="release_calendar_rule",
        )

    assert db.insert_evidence(conn, [row(1.0)]).inserted == 1
    reload = db.insert_evidence(conn, [row(1.0)])  # reload: harmless
    assert (reload.inserted, reload.value_revisions) == (0, 0)
    assert db.insert_evidence(conn, [row(2.0)]).value_revisions == 1  # logged, not applied
    assert conn.execute("SELECT value FROM evidence").fetchone()[0] == 1.0
    assert conn.execute("SELECT count(*) FROM revisions_seen").fetchone()[0] == 1


# --- pit-reviewer finding 1: a corrected time reaches stored rows, but only ever LATER --------


def _eia(available_at, basis="release_calendar_rule", value=1.0):
    from datetime import date

    from ingest.models import EvidenceRow

    return EvidenceRow(
        evidence_id="eia:T:2026-02-27",
        source="eia",
        series_id="T",
        period_start=date(2026, 2, 21),
        period_end=date(2026, 2, 27),
        value=value,
        available_at=available_at,
        available_at_basis=basis,
    )


def _stored(conn):
    return conn.execute("SELECT available_at, available_at_basis FROM evidence").fetchone()


def test_corrected_later_time_replaces_stored_time(conn):
    from datetime import UTC, datetime

    from ingest import db

    early = datetime(2026, 3, 4, 15, 30, tzinfo=UTC)
    late = datetime(2026, 3, 5, 17, 0, tzinfo=UTC)  # e.g. an override found later
    db.insert_evidence(conn, [_eia(early)])
    stats = db.insert_evidence(conn, [_eia(late, "release_calendar_override")])
    assert stats.times_moved_later == 1
    assert _stored(conn) == (late, "release_calendar_override")
    kind, s_at, n_at = conn.execute(
        "SELECT kind, stored_available_at, seen_available_at FROM revisions_seen"
    ).fetchone()
    assert (kind, s_at, n_at) == ("time_moved_later", early, late)


def test_earlier_time_is_logged_but_never_applied(conn):
    from datetime import UTC, datetime

    from ingest import db

    late = datetime(2026, 3, 5, 17, 0, tzinfo=UTC)
    db.insert_evidence(conn, [_eia(late)])
    stats = db.insert_evidence(conn, [_eia(datetime(2026, 3, 4, 15, 30, tzinfo=UTC))])
    assert stats.earlier_ignored == 1
    assert _stored(conn)[0] == late
    assert conn.execute("SELECT kind FROM revisions_seen").fetchone()[0] == "time_earlier_ignored"


def test_same_time_new_basis_is_relabelled(conn):
    from datetime import UTC, datetime

    from ingest import db

    t = datetime(2026, 3, 4, 15, 30, tzinfo=UTC)
    db.insert_evidence(conn, [_eia(t)])
    stats = db.insert_evidence(conn, [_eia(t, "release_calendar_rule_unverified")])
    assert stats.relabelled == 1
    assert _stored(conn) == (t, "release_calendar_rule_unverified")


def test_price_close_time_moved_later_updates_market_time_too(conn):
    from datetime import UTC, date, datetime

    from ingest import db
    from ingest.models import PriceRow

    def price(t):
        return PriceRow(series_id="X", date=date(2026, 3, 4), value=1.0, market_time=t,
                        available_at=t, available_at_basis="market_close_rule")  # fmt: skip

    db.insert_prices(conn, [price(datetime(2026, 3, 4, 17, 0, tzinfo=UTC))])
    later = datetime(2026, 3, 4, 21, 0, tzinfo=UTC)
    assert db.insert_prices(conn, [price(later)]).times_moved_later == 1
    assert conn.execute("SELECT market_time, available_at FROM prices").fetchone() == (later, later)


def test_ignored_earlier_time_still_takes_less_trusted_label(conn):
    from datetime import UTC, datetime

    from ingest import db

    late = datetime(2026, 3, 5, 17, 0, tzinfo=UTC)
    db.insert_evidence(conn, [_eia(late, "release_calendar_override")])
    early = datetime(2026, 3, 4, 15, 30, tzinfo=UTC)
    stats = db.insert_evidence(conn, [_eia(early, "release_calendar_rule_unverified")])
    assert (stats.earlier_ignored, stats.relabelled) == (1, 1)
    assert _stored(conn) == (late, "release_calendar_rule_unverified")


def test_restamp_applies_calendar_without_reload(conn, monkeypatch):
    """A new override reaches stored rows via `ingest calendar`, no re-download needed."""
    from datetime import UTC, date, datetime

    from ingest import calendar, db

    period = date(2026, 2, 27)
    rule = calendar.entry("eia_wpsr", period)
    db.insert_evidence(conn, [_eia(rule.available_at)])
    db.upsert_calendar(conn, [rule])
    assert db.calendar_inconsistencies(conn) == 0

    later = datetime(2026, 3, 5, 22, 0, tzinfo=UTC)
    fixed = rule.model_copy(update={"actual_at": later, "basis": "release_calendar_override"})
    monkeypatch.setattr(calendar, "entry", lambda source, p: fixed)
    db.upsert_calendar(conn, [fixed])
    assert db.calendar_inconsistencies(conn) == 1  # stored row now earlier than its calendar

    stats = db.restamp(conn)
    assert stats.times_moved_later == 1
    assert _stored(conn) == (later, "release_calendar_override")
    assert db.calendar_inconsistencies(conn) == 0


def test_restamp_marks_untimeable_rows_unverified_and_check_counts_missing(conn, monkeypatch):
    from datetime import UTC, datetime

    from ingest import calendar, db

    db.insert_evidence(conn, [_eia(datetime(2026, 3, 4, 15, 30, tzinfo=UTC))])
    assert db.calendar_inconsistencies(conn) == 1  # no calendar row yet: unchecked = wrong

    def refuse(source, period):
        raise ValueError("rule no longer covers this period")

    monkeypatch.setattr(calendar, "entry", refuse)
    stats = db.restamp(conn)
    assert stats.untimeable == 1
    assert _stored(conn)[1] == "release_calendar_rule_unverified"  # time kept, label demoted
