"""The gateway's only way into the database: read-only, and limited to one run's cutoff."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

import psycopg
from dotenv import load_dotenv

from gateway.cutoff import check_as_of

GATED = ("prices", "evidence", "news_builds", "news_stories", "source_loads", "refused_bulletins")


class LockOff(RuntimeError):
    """This login would see everything, so the second lock wouldn't work."""


def gateway_url() -> str:
    """Never falls back to DATABASE_URL: that login can read and change everything."""
    load_dotenv()
    if not (url := os.environ.get("GATEWAY_DATABASE_URL")):
        raise RuntimeError("GATEWAY_DATABASE_URL is not set (run `make gateway-setup`)")
    return url


def check_lock(conn: psycopg.Connection) -> None:
    for table in GATED:
        active, writable = conn.execute(
            "SELECT row_security_active(%s), has_table_privilege(%s, 'INSERT, UPDATE, DELETE')",
            (table, table),
        ).fetchone()
        if not active or writable:
            raise LockOff(f"row-level security is off, or writing is allowed, on {table}")


@contextmanager
def gated(as_of: datetime, url: str | None = None) -> Iterator[psycopg.Connection]:
    """One connection and one read-only transaction, in which only rows public by as_of exist.

    A fresh connection each time, so one run's cutoff can't be left behind for the next. One
    snapshot for the whole call, so a reload halfway through can't mix old and new rows.
    """
    check_as_of(as_of)
    with psycopg.connect(url or gateway_url(), connect_timeout=5) as conn:
        conn.read_only = True
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        check_lock(conn)
        conn.execute("SELECT set_config('gate.as_of', %s, true)", (as_of.isoformat(),))
        yield conn
