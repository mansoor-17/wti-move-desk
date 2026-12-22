"""Postgres access for ingestion: migrations runner and inserts (first value wins; a stored
available_at may only move later).

Only ingestion and developer tools use this module. Agents never touch the database; they go
through the MCP gateway (Phase 3, CLAUDE.md hard rule 5).
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.types.json import Jsonb

from ingest.models import CalendarEntry, EvidenceRow, PriceRow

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
    value_revisions: int = 0  # a different value seen: logged, stored value kept
    times_moved_later: int = 0  # a corrected, later available_at: applied and logged
    relabelled: int = 0  # same time, different basis (e.g. now marked unverified): applied
    earlier_ignored: int = 0  # an earlier available_at: never applied (could leak), logged
    untimeable: int = 0  # restamp: calendar can no longer time the row -> labelled unverified

    def __str__(self) -> str:
        return (
            f"inserted={self.inserted} value_revisions={self.value_revisions}"
            f" times_moved_later={self.times_moved_later} relabelled={self.relabelled}"
            f" earlier_ignored={self.earlier_ignored}"
            + (f" untimeable={self.untimeable}" if self.untimeable else "")
        )


def _log(conn, table, key, kind, *, stored=None, seen=None, s_at=None, n_at=None, s_b=None,
         n_b=None) -> None:  # fmt: skip
    conn.execute(
        "INSERT INTO revisions_seen (table_name, row_key, kind, stored_value, seen_value,"
        " stored_available_at, seen_available_at, stored_basis, seen_basis)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (table, key, kind, stored, seen, s_at, n_at, s_b, n_b),
    )


# Lower = less trusted. Used only to decide which label wins when a time can't move.
TRUST = {
    "release_calendar_rule_unverified": 0,
    "release_calendar_rule": 1,
    "market_close_rule": 1,
    "alfred_vintage_release_time": 1,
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


def insert_evidence(conn: psycopg.Connection, rows: Iterable[EvidenceRow]) -> LoadStats:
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
            conn.execute(
                "UPDATE evidence SET available_at = %s, available_at_basis = %s"
                " WHERE evidence_id = %s",
                (r.available_at, r.available_at_basis, r.evidence_id),
            )

        _reconcile(conn, stats, "evidence", r.evidence_id, stored,
                   (r.value, r.available_at, r.available_at_basis), update,
                   _basis_updater(conn, r.evidence_id, r.available_at_basis))  # fmt: skip
    conn.commit()
    return stats


def _basis_updater(conn, evidence_id: str, basis: str):
    return lambda: conn.execute(
        "UPDATE evidence SET available_at_basis = %s WHERE evidence_id = %s", (basis, evidence_id)
    )


CALENDAR_OF = {"eia": "eia_wpsr", "cftc": "cftc_cot"}


def restamp(conn: psycopg.Connection) -> LoadStats:
    """Re-apply the current release calendar to stored EIA/COT rows, without re-downloading.

    Same rule as a reload: times only move later, less-trusted labels win, everything logged.
    So a new override takes effect on `ingest calendar`, not only after the next `ingest load`.
    """
    from ingest import calendar  # local import: calendar imports nothing from db

    stats = LoadStats()
    rows = conn.execute(
        "SELECT evidence_id, source, period_end, value, available_at, available_at_basis"
        " FROM evidence WHERE source IN ('eia', 'cftc')"
    ).fetchall()
    for evidence_id, source, period_end, value, s_at, s_basis in rows:
        try:
            e = calendar.entry(CALENDAR_OF[source], period_end)
        except ValueError:
            # The calendar can no longer time this row. Keep the time (never move it earlier),
            # but mark it unverified so later phases refuse days that depend on it.
            if s_basis != "release_calendar_rule_unverified":
                _basis_updater(conn, evidence_id, "release_calendar_rule_unverified")()
                _log(conn, "evidence", evidence_id, "basis_relabelled", s_at=s_at, n_at=s_at,
                     s_b=s_basis, n_b="release_calendar_rule_unverified")  # fmt: skip
            stats.untimeable += 1
            continue
        upsert_calendar(conn, [e], commit=False)  # every stored row gets its calendar entry
        n_at, n_basis = e.available_at, e.basis

        def update(evidence_id=evidence_id, n_at=n_at, n_basis=n_basis):
            conn.execute(
                "UPDATE evidence SET available_at = %s, available_at_basis = %s"
                " WHERE evidence_id = %s",
                (n_at, n_basis, evidence_id),
            )

        _reconcile(conn, stats, "evidence", evidence_id, (value, s_at, s_basis),
                   (value, n_at, n_basis), update,
                   _basis_updater(conn, evidence_id, n_basis))  # fmt: skip
    conn.commit()
    return stats


def calendar_inconsistencies(conn: psycopg.Connection) -> int:
    """Stored EIA/COT rows public EARLIER than their calendar entry, or with no calendar entry
    at all (unchecked counts as wrong). Must be 0."""
    return conn.execute(
        "SELECT count(*) FROM evidence e LEFT JOIN release_calendar c"
        " ON c.source = CASE e.source WHEN 'eia' THEN 'eia_wpsr' WHEN 'cftc' THEN 'cftc_cot' END"
        " AND c.period = e.period_end"
        " WHERE e.source IN ('eia', 'cftc')"
        " AND (c.period IS NULL OR e.available_at < coalesce(c.actual_at, c.scheduled_at))"
    ).fetchone()[0]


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
