"""The point-in-time rules, in one place (DESIGN.md §4.1). Nothing here can be configured looser.

Plain functions with no database or network, shared by everything that asks "may this be seen?":
the token issuer, the gateway's queries and the fingerprint.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from ingest import config
from ingest.timeutil import NY, WINDOW_CLOSE, ensure_utc, et_to_utc

UNVERIFIED = "release_calendar_rule_unverified"
# Being a few days wrong about when a report came out can't matter once it is this old.
# Migration 006 repeats the number (2160 hours); a test compares the two.
UNVERIFIED_MIN_AGE = timedelta(days=90)


class DayRefused(ValueError):
    """This day must not be explained: its 14:30 ET cutoff is, or may be, too late."""


def _refusal(day: date) -> str | None:
    if (day.month, day.day) == (12, 24):
        return "WTI futures settle at 13:30 ET on Christmas Eve, before the 14:30 cutoff"
    for item in config.load("calendars/early_close.yaml")["refused_days"]:
        if item["day"] == day:
            return item["note"]
    return None


def as_of_for(day: date) -> datetime:
    """Day T's cutoff: 14:30 New York time, as UTC."""
    if why := _refusal(day):
        raise DayRefused(f"no run for {day}: {why}")
    return et_to_utc(day, WINDOW_CLOSE)


def check_as_of(as_of: datetime) -> date:
    """The day this cutoff belongs to. Refuses anything that isn't exactly a day's cutoff."""
    as_of = ensure_utc(as_of)
    day = as_of.astimezone(NY).date()
    if as_of_for(day) != as_of:
        raise ValueError("as_of is not 14:30 New York time")
    return day


def visible(available_at: datetime, basis: str, as_of: datetime) -> bool:
    """The gate, for a row already in hand. The gateway re-checks every row with this."""
    if ensure_utc(available_at) > ensure_utc(as_of):
        return False
    return basis != UNVERIFIED or available_at < as_of - UNVERIFIED_MIN_AGE


def utc_text(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
