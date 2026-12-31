"""Postgres access for ingestion: migrations runner and inserts (first value wins; a stored
available_at may only move later).

Only ingestion and developer tools use this module. Agents never touch the database; they go
through the MCP gateway (Phase 3, CLAUDE.md hard rule 5).
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import astuple, dataclass
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.types.json import Jsonb

from ingest.models import FED, CalendarEntry, EvidenceRow, PriceRow

MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def database_url() -> str:
    load_dotenv()
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set (copy .env.example to .env)")
    return url


@contextmanager
def connect(url: str | None = None) -> Iterator[psycopg.Connection]:
    with psycopg.connect(url or database_url()) as conn:
        yield conn


def migrate(conn: psycopg.Connection) -> list[str]:
    """Apply ingest/migrations/NNN_*.sql in order, once each. Returns names applied now."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
    )
    done = {r[0] for r in conn.execute("SELECT name FROM schema_migrations")}
    applied = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name in done:
            continue
        with conn.transaction():
            conn.execute(path.read_text())
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
        applied.append(path.name)
    conn.commit()
    return applied


@dataclass
class LoadStats:
    """What a load did. Values are first-write-wins; times may only move later (ADR-004)."""

    inserted: int = 0
    value_revisions: int = 0  # a different value or text seen: logged, stored one kept
    times_moved_later: int = 0  # a corrected, later available_at: applied and logged
    relabelled: int = 0  # same time, different basis (e.g. now marked unverified): applied
    earlier_ignored: int = 0  # an earlier available_at: never applied (could leak), logged
    untimeable: int = 0  # restamp: calendar can no longer time the row -> labelled unverified
    removed: int = 0  # restamp: a Fed decision that is no longer in our list

    def __add__(self, other: LoadStats) -> LoadStats:
        return LoadStats(*(a + b for a, b in zip(astuple(self), astuple(other), strict=True)))

    def __str__(self) -> str:
        return (
            f"inserted={self.inserted} value_revisions={self.value_revisions}"
            f" times_moved_later={self.times_moved_later} relabelled={self.relabelled}"
            f" earlier_ignored={self.earlier_ignored}"
            + (f" untimeable={self.untimeable}" if self.untimeable else "")
            + (f" removed={self.removed}" if self.removed else "")
        )


def _log(conn, table, key, kind, *, stored=None, seen=None, s_at=None, n_at=None, s_b=None,
         n_b=None, text=None) -> None:  # fmt: skip
    row = (table, key, kind, stored, seen, s_at, n_at, s_b, n_b, text)
    # These kinds change nothing stored, so the same difference shows up again on every run.
    # Skip it when it repeats the last one logged; a value that flips back is still recorded.
    if kind in ("value", "time_earlier_ignored", "text"):
        last = conn.execute(
            "SELECT table_name, row_key, kind, stored_value, seen_value, stored_available_at,"
            " seen_available_at, stored_basis, seen_basis, seen_text FROM revisions_seen"
            " WHERE table_name = %s AND row_key = %s AND kind = %s ORDER BY id DESC LIMIT 1",
            (table, key, kind),
        ).fetchone()
        if last == row:
            return
    conn.execute(
        "INSERT INTO revisions_seen (table_name, row_key, kind, stored_value, seen_value,"
        " stored_available_at, seen_available_at, stored_basis, seen_basis, seen_text)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        row,
    )


# Lower = less trusted. Used only to decide which label wins when a time can't move.
TRUST = {
    "release_calendar_rule_unverified": 0,
    "release_calendar_rule": 1,
    "market_close_rule": 1,
    "alfred_vintage_release_time": 1,
    "gdelt_first_seen": 1,
    "nhc_issue_time": 1,
    "fomc_statement_time": 2,
    "release_calendar_override": 2,
}


def _reconcile(conn, stats, table, key, stored, new, update_time, update_basis) -> None:
    """Compare a reloaded row with the stored one. stored/new = (value, available_at, basis).

    The stored value always wins (first-release semantics). The stored available_at may only
    move LATER: a corrected calendar that says "this was public later than we thought" must
    reach rows already stored, or the gate would keep trusting the too-early time. A correction
    that says "earlier" is logged but not applied; that costs a little recall, never a leak.
    """
    (s_val, s_at, s_basis), (n_val, n_at, n_basis) = stored, new
    if s_val != n_val:
        _log(conn, table, key, "value", stored=s_val, seen=n_val)
        stats.value_revisions += 1
    if n_at > s_at:
        update_time()
        _log(conn, table, key, "time_moved_later", s_at=s_at, n_at=n_at, s_b=s_basis, n_b=n_basis)
        stats.times_moved_later += 1
    elif n_at < s_at:
        _log(conn, table, key, "time_earlier_ignored", s_at=s_at, n_at=n_at, s_b=s_basis,
             n_b=n_basis)  # fmt: skip
        stats.earlier_ignored += 1
        # The time stays; but a LESS trusted label must still win, or a stale "verified" label
        # could let a later phase trust this row.
        if TRUST.get(n_basis, 0) < TRUST.get(s_basis, 0):
            update_basis()
            _log(conn, table, key, "basis_relabelled", s_at=s_at, n_at=s_at, s_b=s_basis,
                 n_b=n_basis)  # fmt: skip
            stats.relabelled += 1
    elif s_basis != n_basis:
        update_time()
        _log(conn, table, key, "basis_relabelled", s_at=s_at, n_at=n_at, s_b=s_basis, n_b=n_basis)
        stats.relabelled += 1


def insert_prices(conn: psycopg.Connection, rows: Iterable[PriceRow]) -> LoadStats:
    stats = LoadStats()
    for r in rows:
        cur = conn.execute(
            "INSERT INTO prices (series_id, date, value, market_time, available_at,"
            " available_at_basis, source) VALUES (%s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (series_id, date) DO NOTHING",
            (r.series_id, r.date, r.value, r.market_time, r.available_at,
             r.available_at_basis, r.source),
        )  # fmt: skip
        if cur.rowcount:
            stats.inserted += 1
            continue
        stored = conn.execute(
            "SELECT value, available_at, available_at_basis FROM prices"
            " WHERE series_id = %s AND date = %s",
            (r.series_id, r.date),
        ).fetchone()

        def update(r=r):
            conn.execute(
                "UPDATE prices SET market_time = %s, available_at = %s, available_at_basis = %s"
                " WHERE series_id = %s AND date = %s",
                (r.market_time, r.available_at, r.available_at_basis, r.series_id, r.date),
            )

        def update_basis(r=r):
            conn.execute(
                "UPDATE prices SET available_at_basis = %s WHERE series_id = %s AND date = %s",
                (r.available_at_basis, r.series_id, r.date),
            )

        _reconcile(conn, stats, "prices", f"{r.series_id}:{r.date}", stored,
                   (r.value, r.available_at, r.available_at_basis), update,
                   update_basis)  # fmt: skip
    conn.commit()
    return stats


def insert_evidence(
    conn: psycopg.Connection, rows: Iterable[EvidenceRow], commit: bool = True
) -> LoadStats:
    stats = LoadStats()
    for r in rows:
        cur = conn.execute(
            "INSERT INTO evidence (evidence_id, source, series_id, period_start, period_end,"
            " value, unit, available_at, available_at_basis, payload_json, title, url)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (evidence_id) DO NOTHING",
            (r.evidence_id, r.source, r.series_id, r.period_start, r.period_end, r.value,
             r.unit, r.available_at, r.available_at_basis, Jsonb(r.payload), r.title, r.url),
        )  # fmt: skip
        if cur.rowcount:
            stats.inserted += 1
            continue
        stored = conn.execute(
            "SELECT value, available_at, available_at_basis FROM evidence WHERE evidence_id = %s",
            (r.evidence_id,),
        ).fetchone()

        def update(r=r):
            # Stories built with the old time are wrong now. The database refuses the update while
            # they exist; they are rebuilt on demand.
            conn.execute(
                "DELETE FROM news_builds WHERE day IN"
                " (SELECT day FROM news_story_articles WHERE evidence_id = %s)",
                (r.evidence_id,),
            )
            conn.execute(
                "UPDATE evidence SET available_at = %s, available_at_basis = %s"
                " WHERE evidence_id = %s",
                (r.available_at, r.available_at_basis, r.evidence_id),
            )

        _reconcile(conn, stats, "evidence", r.evidence_id, stored,
                   (r.value, r.available_at, r.available_at_basis), update,
                   _basis_updater(conn, r.evidence_id, r.available_at_basis))  # fmt: skip
    if commit:
        conn.commit()
    return stats


def _basis_updater(conn, evidence_id: str, basis: str):
    return lambda: conn.execute(
        "UPDATE evidence SET available_at_basis = %s WHERE evidence_id = %s", (basis, evidence_id)
    )


# Evidence sources timed by a release calendar. The one place that lists them.
CALENDAR_OF = {"eia": "eia_wpsr", "cftc": "cftc_cot"}
UNVERIFIED = "release_calendar_rule_unverified"
# Payload key: why CFTC's own creation date contradicts our calendar for this row. While it is
# there, the row stays unverified, whatever the calendar says. Otherwise the next restamp (every
# load ends with one) would give the trusted label straight back.
DOUBT = "release_doubt"


def insert_cot(
    conn: psycopg.Connection, rows: list[EvidenceRow], doubted: dict[str, str]
) -> LoadStats:
    """Store the COT rows that passed the check in ingest/sources/cot.py, and take the trusted label
    from stored rows that failed it (`doubted`: evidence ID -> why). Their time stays: the check
    says that something is wrong, not what is right. A row that passes later is trusted again."""
    stats = insert_evidence(conn, rows, commit=False)
    conn.execute(
        "UPDATE evidence SET payload_json = payload_json - %s::text"
        " WHERE evidence_id = ANY(%s) AND payload_json ? %s",
        (DOUBT, [r.evidence_id for r in rows], DOUBT),
    )
    for evidence_id, why in doubted.items():
        stored = conn.execute(
            "SELECT available_at, available_at_basis FROM evidence WHERE evidence_id = %s",
            (evidence_id,),
        ).fetchone()
        if stored is None:
            continue
        conn.execute(
            "UPDATE evidence SET payload_json = payload_json || %s WHERE evidence_id = %s",
            (Jsonb({DOUBT: why}), evidence_id),
        )
        at, basis = stored
        if basis != UNVERIFIED:
            _basis_updater(conn, evidence_id, UNVERIFIED)()
            _log(conn, "evidence", evidence_id, "basis_relabelled", s_at=at, n_at=at, s_b=basis,
                 n_b=UNVERIFIED)  # fmt: skip
            stats.relabelled += 1
    conn.commit()
    return stats


def _entry_or_none(calendar_source: str, period) -> CalendarEntry | None:
    """The current files' answer; None when they can't time the period. A broken file raises."""
    from ingest import calendar  # local import: calendar imports nothing from db

    try:
        return calendar.entry(calendar_source, period)
    except calendar.UntimeablePeriod:
        return None


def _refresh_stored_calendar(conn) -> None:
    """Bring every stored calendar entry in line with the current files. An entry the files can
    no longer time is deleted: left behind, it would look like a trusted release time."""
    for source, period in conn.execute("SELECT source, period FROM release_calendar").fetchall():
        e = _entry_or_none(source, period)
        if e is None:
            conn.execute(
                "DELETE FROM release_calendar WHERE source = %s AND period = %s", (source, period)
            )
        else:
            upsert_calendar(conn, [e], commit=False)


def restamp(conn: psycopg.Connection) -> LoadStats:
    """Re-apply the current release calendar to stored EIA/COT rows, without re-downloading.

    Same rule as a reload: times only move later, everything logged. The label follows the files;
    when an earlier time is ignored, only a less-trusted label is taken.
    So a new override takes effect on `ingest calendar`, not only after the next `ingest load`.
    All or nothing: a broken calendar file raises before any change, and the commit is last.
    """
    from ingest import calendar

    calendar.validate()
    stats = LoadStats()
    _refresh_stored_calendar(conn)
    rows = conn.execute(
        "SELECT evidence_id, source, period_end, value, available_at, available_at_basis,"
        " payload_json FROM evidence WHERE source = ANY(%s)",
        (list(CALENDAR_OF),),
    ).fetchall()
    for evidence_id, source, period_end, value, s_at, s_basis, payload in rows:
        e = _entry_or_none(CALENDAR_OF[source], period_end)
        if e is None:
            # The calendar can no longer time this row. Keep the time (never move it earlier),
            # but mark it unverified so later phases refuse days that depend on it.
            if s_basis != UNVERIFIED:
                _basis_updater(conn, evidence_id, UNVERIFIED)()
                _log(conn, "evidence", evidence_id, "basis_relabelled", s_at=s_at, n_at=s_at,
                     s_b=s_basis, n_b=UNVERIFIED)  # fmt: skip
            stats.untimeable += 1
            continue
        upsert_calendar(conn, [e], commit=False)  # every stored row gets its calendar entry
        n_at, n_basis = e.available_at, UNVERIFIED if DOUBT in payload else e.basis

        def update(evidence_id=evidence_id, n_at=n_at, n_basis=n_basis):
            conn.execute(
                "UPDATE evidence SET available_at = %s, available_at_basis = %s"
                " WHERE evidence_id = %s",
                (n_at, n_basis, evidence_id),
            )

        _reconcile(conn, stats, "evidence", evidence_id, (value, s_at, s_basis),
                   (value, n_at, n_basis), update,
                   _basis_updater(conn, evidence_id, n_basis))  # fmt: skip
        # The note explains the release time, so it follows the time. When an earlier time was
        # ignored, the stored time stays and so does its note.
        if n_at >= s_at and payload.get("release_note") != e.note:
            conn.execute(
                "UPDATE evidence SET payload_json = %s WHERE evidence_id = %s",
                (Jsonb({**payload, "release_note": e.note}), evidence_id),
            )
    _restamp_fed(conn, stats)
    conn.commit()
    return stats


def _fed_rows(conn) -> list[tuple]:
    """(evidence_id, value, available_at, basis, the file's entry or None) per stored decision."""
    from ingest import calendar

    known = {d.day: d for d in calendar.fed_decisions()}
    rows = conn.execute(
        "SELECT evidence_id, period_end, value, available_at, available_at_basis FROM evidence"
        " WHERE series_id = %s",
        (FED,),
    ).fetchall()
    return [(i, value, at, basis, known.get(day)) for i, day, value, at, basis in rows]


def _restamp_fed(conn, stats: LoadStats) -> None:
    """Our list of statements is typed by hand. When a mistake in it is corrected, a row under the
    wrong date has to go, or the same decision would be served twice, once too early."""
    for evidence_id, value, s_at, basis, d in _fed_rows(conn):
        if d is None:
            conn.execute("DELETE FROM evidence WHERE evidence_id = %s", (evidence_id,))
            _log(conn, "evidence", evidence_id, "removed", stored=value, s_at=s_at, s_b=basis)
            stats.removed += 1
            continue

        def update(evidence_id=evidence_id, at=d.available_at):
            conn.execute(
                "UPDATE evidence SET available_at = %s WHERE evidence_id = %s", (at, evidence_id)
            )

        _reconcile(conn, stats, "evidence", evidence_id, (value, s_at, basis),
                   (value, d.available_at, basis), update, None)  # fmt: skip


@dataclass(frozen=True)
class CalendarCheck:
    """Stored rows vs the CURRENT calendar files (not vs the stored copy, which can be stale)."""

    early: int = 0  # public earlier than the calendar says: a leak
    overtrusted: int = 0  # label more trusted than the calendar's
    missing: int = 0  # row with no stored calendar entry
    stale: int = 0  # stored calendar entry that no longer matches the files
    untimeable: int = 0  # the calendar can't time the row; fine once labelled unverified
    later: int = 0  # public later than the files say: safe, but may mean an override was lost
    unlisted: int = 0  # a Fed decision that isn't in our list: likely a corrected typo

    @property
    def ok(self) -> bool:
        return not (self.early or self.overtrusted or self.missing or self.stale or self.unlisted)


def check_calendar(conn: psycopg.Connection) -> CalendarCheck:
    """Read-only. The counts in `ok` must be 0; `ingest calendar` fixes them."""
    stored = {
        (source, period): rest
        for source, period, *rest in conn.execute(
            "SELECT source, period, scheduled_at, actual_at, basis FROM release_calendar"
        )
    }
    stale = 0
    for (source, period), rest in stored.items():
        e = _entry_or_none(source, period)
        stale += e is None or rest != [e.scheduled_at, e.actual_at, e.basis]

    early = overtrusted = missing = untimeable = later = 0
    for source, period, available_at, basis, doubted in conn.execute(
        "SELECT source, period_end, available_at, available_at_basis, payload_json ? %s"
        " FROM evidence WHERE source = ANY(%s)",
        (DOUBT, list(CALENDAR_OF)),
    ).fetchall():
        key = (CALENDAR_OF[source], period)
        e = _entry_or_none(*key)
        untimeable += e is None
        early += e is not None and available_at < e.available_at
        later += e is not None and available_at > e.available_at
        missing += e is not None and key not in stored
        allowed = UNVERIFIED if e is None or doubted else e.basis
        overtrusted += TRUST.get(basis, 0) > TRUST[allowed]
    fed = _fed_rows(conn)
    early += sum(d is not None and at < d.available_at for _, _, at, _, d in fed)
    later += sum(d is not None and at > d.available_at for _, _, at, _, d in fed)
    unlisted = sum(d is None for *_, d in fed)
    return CalendarCheck(early, overtrusted, missing, stale, untimeable, later, unlisted)


def upsert_calendar(
    conn: psycopg.Connection, entries: Iterable[CalendarEntry], commit: bool = True
) -> int:
    """The calendar is derived config (rule + overrides), so it is replaced, not first-write."""
    n = 0
    for e in entries:
        conn.execute(
            "INSERT INTO release_calendar (source, period, scheduled_at, actual_at, basis, note)"
            " VALUES (%s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (source, period) DO UPDATE SET scheduled_at = EXCLUDED.scheduled_at,"
            " actual_at = EXCLUDED.actual_at, basis = EXCLUDED.basis, note = EXCLUDED.note",
            (e.source, e.period, e.scheduled_at, e.actual_at, e.basis, e.note),
        )
        n += 1
    if commit:
        conn.commit()
    return n


# --- news (Phase 2) -------------------------------------------------------------------------


def log_bigquery(conn, purpose, status, estimated: int, billed: int, detail=None) -> None:
    """Committed at once, so a later failure can't erase what was spent."""
    conn.execute(
        "INSERT INTO bigquery_log (purpose, status, bytes_estimated, bytes_billed, detail)"
        " VALUES (%s, %s, %s, %s, %s)",
        (purpose, status, estimated, billed, detail),
    )
    conn.commit()


def bigquery_bytes_this_month(conn) -> int:
    return int(
        conn.execute(
            "SELECT coalesce(sum(bytes_billed), 0) FROM bigquery_log"
            " WHERE ran_at >= date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"
        ).fetchone()[0]
    )


def replace_news_day(
    conn,
    source: str,
    utc_day,
    rows: list[EvidenceRow],
    *,
    batches_seen=None,
    filter_version=None,
) -> LoadStats:
    """Store a day's rows and mark the day loaded, in one transaction.

    When the oil filter changed since the last load, the day's rows are chosen afresh: rows the new
    filter drops are removed, and so are story builds that read this day (they are rebuilt on
    demand). Rows that stay keep their first-seen time as always.
    """
    old = conn.execute(
        "SELECT filter_version FROM source_loads WHERE source = %s AND utc_day = %s",
        (source, utc_day),
    ).fetchone()
    if old and old[0] != filter_version:
        dropped = (
            "SELECT evidence_id FROM evidence WHERE source = %(source)s"
            " AND (available_at AT TIME ZONE 'UTC')::date = %(day)s"
            " AND NOT evidence_id = ANY(%(keep)s)"
        )
        args = {"source": source, "day": utc_day, "keep": [r.evidence_id for r in rows]}
        if source == "gdelt":  # stories are made from GDELT articles only
            conn.execute(
                "DELETE FROM news_builds WHERE as_of >= %(day)s::timestamp AT TIME ZONE 'UTC'"
                " AND lookback_start < (%(day)s::date + 1)::timestamp AT TIME ZONE 'UTC'",
                args,
            )
        conn.execute(f"DELETE FROM evidence WHERE evidence_id IN ({dropped})", args)
    stats = insert_evidence(conn, rows, commit=False)
    _mark_loaded(conn, source, utc_day, len(rows), batches_seen, filter_version)
    conn.commit()
    return stats


def _mark_loaded(conn, source, utc_day, rows_kept, batches_seen, filter_version) -> None:
    conn.execute(
        "INSERT INTO source_loads (source, utc_day, rows_kept, batches_seen, filter_version)"
        " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (source, utc_day) DO UPDATE SET"
        " rows_kept = EXCLUDED.rows_kept, batches_seen = EXCLUDED.batches_seen,"
        " filter_version = EXCLUDED.filter_version, loaded_at = now()",
        (source, utc_day, rows_kept, batches_seen, filter_version),
    )


def stored_bulletins(
    conn, start: datetime, end: datetime, ids: list[str]
) -> dict[str, tuple[str, datetime]]:
    """Stored storm bulletins that became public in [start, end), plus any named in `ids`, whatever
    their time: evidence ID -> (text, available_at)."""
    rows = conn.execute(
        "SELECT evidence_id, payload_json->>'text', available_at FROM evidence"
        " WHERE source = 'nhc'"
        " AND ((available_at >= %s AND available_at < %s) OR evidence_id = ANY(%s))",
        (start, end, ids),
    )
    return {evidence_id: (text, at.astimezone(UTC)) for evidence_id, text, at in rows}


def refused_bulletins(conn, start: datetime, end: datetime) -> list[tuple[str, datetime]]:
    """(text, possible_from) of every refused bulletin that may have come out in the range."""
    rows = conn.execute(
        "SELECT text, possible_from FROM refused_bulletins WHERE source = 'nhc'"
        " AND possible_from >= %s AND possible_from < %s ORDER BY possible_from, text",
        (start, end),
    )
    return [(text, at.astimezone(UTC)) for text, at in rows]


def store_bulletins(
    conn,
    days: list,
    rows: list[EvidenceRow],
    *,
    rule: str,
    remove: list[str],
    refused: list[tuple[datetime, str, str, bool]],
    accepted: list[str],
    changed: dict[str, str],
) -> LoadStats:
    """Store a load of storm bulletins, its refusals and its loaded marks, in one transaction.

    `rows`: new bulletins, plus every accepted one already stored on these days, read again from
    its STORED text. What we read out of a text (title, payload) follows the current rule; the text
    itself never changes. A row is removed only when named in `remove`: one that is merely absent
    from a download may be missing because the archive was having a bad day.
    `refused`: (possible_from, reason, text, leaves_gap). For the same reason these are only added
    or updated. One goes away only when its own text is in `accepted`.
    `changed`: evidence ID -> text, where the archive now has another text than we stored. The
    first one stays, as with values, and the other is only logged.
    """
    conn.execute("DELETE FROM evidence WHERE source = 'nhc' AND evidence_id = ANY(%s)", (remove,))
    stats = insert_evidence(conn, rows, commit=False)
    for r in rows:  # the period is the New York day of the stored time, which may just have moved
        conn.execute(
            "UPDATE evidence SET title = %s, payload_json = %s,"
            " period_start = (available_at AT TIME ZONE 'America/New_York')::date,"
            " period_end = (available_at AT TIME ZONE 'America/New_York')::date"
            " WHERE evidence_id = %s",
            (r.title, Jsonb(r.payload), r.evidence_id),
        )
    for evidence_id, text in changed.items():
        _log(conn, "evidence", evidence_id, "text", text=text)
        stats.value_revisions += 1
    conn.execute(
        "DELETE FROM refused_bulletins WHERE source = 'nhc' AND text = ANY(%s)",
        (accepted,),
    )
    for possible_from, reason, text, leaves_gap in refused:
        conn.execute(
            "INSERT INTO refused_bulletins"
            " (source, utc_day, possible_from, reason, text, leaves_gap)"
            " VALUES ('nhc', %s, %s, %s, %s, %s) ON CONFLICT (source, possible_from, md5(text))"
            " DO UPDATE SET reason = EXCLUDED.reason, leaves_gap = EXCLUDED.leaves_gap",
            (possible_from.astimezone(UTC).date(), possible_from, reason, text, leaves_gap),
        )
    for day in days:
        kept = sum(r.available_at.date() == day for r in rows)
        _mark_loaded(conn, "nhc", day, kept, None, rule)
    conn.commit()
    return stats


def news_day_loaded(conn, source: str, utc_day, filter_version=None) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM source_loads WHERE source = %s AND utc_day = %s"
            " AND filter_version IS NOT DISTINCT FROM %s",
            (source, utc_day, filter_version),
        ).fetchone()
        is not None
    )
