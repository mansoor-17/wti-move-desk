"""Federal Reserve rate decisions, one row per statement (DESIGN.md §3).

ALFRED only has the target rate in force on each day, and a new rate takes effect the day after its
announcement. Read like that, the cut of 17 September 2025 looks like news of the 18th, and a
meeting that changes nothing leaves no trace. So the times come from the Fed's own statements
(config/calendars/fomc.yaml), and the value from ALFRED: the first release for the day after.

That value is served from the statement on, although ALFRED had it only a day later. This is safe
because the statement itself gives the number: the calendar file repeats it, and if the two differ
nothing is stored.

The file is typed by hand, and the rate can't show a wrong date for a meeting that changed nothing.
So before a decision is stored, its page on the Fed's site must exist and print the same date and
time.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from ingest import calendar, config
from ingest.models import FED, EvidenceRow
from ingest.sources import alfred
from ingest.sources._http import get_text
from ingest.timeutil import NY

PAGE = "https://www.federalreserve.gov/newsevents/pressreleases/monetary{day:%Y%m%d}a.htm"
DAY = timedelta(days=1)


def parse(observations: list[dict[str, Any]], start: date, end: date):
    """Returns (rows, decisions from `start` to `end` that ALFRED can't fill in yet)."""
    rate = {d: float(o["value"]) for d, o in alfred.first_releases(observations).items()}
    rows, waiting = [], []
    decisions = calendar.fed_decisions()
    for last, d in zip([None, *decisions], decisions, strict=False):
        if not start <= d.day <= end:
            continue
        before, after = rate.get(str(d.day)), rate.get(str(d.day + DAY))
        if before is None or after is None:
            waiting.append(d.day)
            continue
        if after != d.upper:
            raise ValueError(
                f"Fed decision of {d.day}: the statement says {d.upper}, ALFRED says {after}"
            )
        # Otherwise the date is a day late (a change would read as "unchanged") or one is missing.
        if last and before != last.upper:
            raise ValueError(
                f"Fed decision of {d.day}: ALFRED's rate that day is {before}, but the decision"
                f" before it ({last.day}) set {last.upper}"
            )
        rows.append(
            EvidenceRow(
                evidence_id=f"alfred:{FED}:{d.day}",
                source="alfred",
                series_id=FED,
                period_start=d.day,
                period_end=d.day,
                value=after,
                unit="percent",
                available_at=d.available_at,
                available_at_basis="fomc_statement_time",
                payload={
                    "first_release": True,
                    "previous": before,
                    "change": round(after - before, 4),
                    "effective": str(d.day + DAY),
                    "note": d.note,
                },
                title=config.sources()["alfred_macro"][FED]["title"],
                url=PAGE.format(day=d.day),
            )
        )
    return rows, waiting


def check_page(row: EvidenceRow, page: str) -> None:
    """The Fed's page for this row prints the same day and time as our file."""
    at = row.available_at.astimezone(NY)
    hour, half = at.hour % 12 or 12, "a" if at.hour < 12 else "p"
    day = re.search(r"article__time[^>]*>\s*([A-Z][a-z]+) 0?(\d+), (\d{4})", page)
    clock = re.search(r"For release at (\d{1,2}):(\d\d) ([ap])\.m\.", page)
    if not day or day.groups() != (f"{at:%B}", str(at.day), str(at.year)):
        raise ValueError(f"Fed decision of {row.period_end}: its page doesn't show that date")
    if not clock or clock.groups() != (str(hour), f"{at:%M}", half):
        raise ValueError(
            f"Fed decision of {row.period_end}: our file says {at:%H:%M} ET, but its page says"
            f" {clock[0] if clock else 'no release time'}"
        )


def load(start: date, end: date, stored=frozenset()):
    """`stored`: (evidence ID, time) of rows we already have. Their pages were checked before."""
    series = config.sources()["alfred_macro"][FED]["alfred_series"]
    rows, waiting = parse(alfred.fetch(series, start, end + DAY), start, end)
    for row in rows:
        if (row.evidence_id, row.available_at) not in stored:
            check_page(row, get_text(row.url, {}))
    return rows, waiting
