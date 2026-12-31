"""Official releases and WTI prices that were due but aren't stored. Read-only.

Without this, a missing EIA week looks like an ordinary day: status just shows the week before.

- EIA and CFTC: the release calendar says what was due and when, so each hole can be named.
- Fed decisions: our list of statements and planned meetings says what was due.
- Other ALFRED series: there is no stored calendar. A hole before a stored period can be named, but
  not when it was due. After the last stored period only silence is visible, so a series is reported
  once nothing new has come for longer than normal. A release that is only a few days late is
  therefore not noticed there.
- WTI prices: due every weekday, except stock-exchange holidays and the days FRED leaves blank. A
  hole here does the most harm: a window starts at the previous stored price, so one lost day makes
  the next window open too early, and old news would count as new.

Why not a "last downloaded" log: a download can succeed and still lack this week's number.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import cache

import holidays as holidays_lib

from ingest import calendar, config
from ingest.models import FED
from ingest.sources.alfred import period_of
from ingest.timeutil import NY, WINDOW_CLOSE, et_to_utc

WTI = "DCOILWTICO"
COT_SERIES = "COT_DISAGG_FUT_067651"

# Longest normal wait between releases since 2019, outside the 2025 shutdown: 36, 8 and 56 days.
MAX_SILENCE = {
    "monthly": timedelta(days=45),
    "weekly_sat": timedelta(days=10),
    "meeting": calendar.FED_MAX_GAP,
}
SHOWN = 5
NOTE = {
    "cftc": " (a holiday week's report may be dated the Monday before)",
    "alfred": " (release date unknown)",
    "fred": " (FRED posts a price about 2 days late)",
}


@dataclass(frozen=True)
class Missing:
    source: str
    series_id: str
    periods: tuple[date, ...] = ()
    silent_since: datetime | None = None  # ALFRED only: the last release we have

    def __str__(self) -> str:
        why = []
        if self.periods:
            more = len(self.periods) - SHOWN
            why.append(
                "MISSING "
                + ", ".join(map(str, self.periods[-SHOWN:]))
                + (f" and {more} earlier" if more > 0 else "")
                + ("" if self.series_id == FED else NOTE.get(self.source, ""))
            )
        if self.silent_since:
            why.append(
                f"nothing new since {self.silent_since.astimezone(NY):%Y-%m-%d}:"
                " not loaded, or published late"
            )
        return f"{self.source:<6} {self.series_id:<22} {'; '.join(why) or 'nothing loaded'}"


def releases(
    conn,
    as_of: datetime,
    now: datetime | None = None,
    since: date | None = None,
    *,
    hindsight: bool = True,
) -> list[Missing]:
    """Every configured series with something due by `as_of` (and by now) that isn't stored.

    Starts at a fixed date, not at the first stored row: otherwise missing old weeks, or a series
    whose rows are all later than as_of, would pass as complete.

    `hindsight` is for the operator, who asks "is our data whole?": a report stored with a late
    release date is not missing. The gateway turns it off. Nobody could know at the time why a
    report was late, so rows from after the cutoff must not explain it.
    """
    since = since or config.sources()["history_from"]
    cutoff = min(as_of, now or datetime.now(UTC))
    stored: dict[tuple[str, str], dict[date, datetime]] = {}
    for source, series, period, at in conn.execute(
        "SELECT source, series_id, period_end, available_at FROM evidence"
        " WHERE source IN ('eia', 'cftc', 'alfred') AND (%s OR available_at <= %s)",
        (hindsight, cutoff),
    ):
        stored.setdefault((source, series), {})[period] = at

    src = config.sources()
    out = []
    for source, series, find in (
        *(("eia", s, _eia) for s in src["eia_weekly"]),
        ("cftc", COT_SERIES, _cot),
        *(("alfred", s, _fed if s == FED else _alfred) for s in src["alfred_macro"]),
    ):
        have = stored.get((source, series))
        m = find(series, have, since, cutoff) if have else Missing(source, series)
        if m:
            out.append(m)
    last = cutoff.astimezone(NY).date()
    if et_to_utc(last, WINDOW_CLOSE) > cutoff:
        last -= timedelta(days=1)
    if holes := wti_prices(conn, since, last):
        out.append(Missing("fred", WTI, tuple(holes)))
    return out


def previous_price_day(conn, day: date) -> date | None:
    """The trading day before `day`, according to the stored WTI prices."""
    return conn.execute(
        "SELECT max(date) FROM prices WHERE series_id = %s AND date < %s", (WTI, day)
    ).fetchone()[0]


def wti_prices(conn, first: date, last: date) -> list[date]:
    """Days from `first` to `last`, both included, that should have a WTI price but don't."""
    have = {
        r[0]
        for r in conn.execute(
            "SELECT date FROM prices WHERE series_id = %s AND date BETWEEN %s AND %s",
            (WTI, first, last),
        )
    }
    blank = set(config.sources()["wti_blank_days"])
    days = (first + timedelta(days=i) for i in range((last - first).days + 1))
    return [
        d
        for d in days
        if d.weekday() < 5 and d not in have | blank and d not in _exchange_holidays(d.year)
    ]


def series_holes(conn, series: str, first: date, last: date) -> list[date]:
    """WTI trading days from `first` to `last` on which `series` should have a value but doesn't.

    WTI's own days are the calendar, so check wti_prices() first. A day FRED itself leaves blank for
    this series (fred_blank_days) is not a hole.
    """
    blank = config.sources()["fred_blank_days"].get(series, [])
    return [
        r[0]
        for r in conn.execute(
            "SELECT w.date FROM prices w WHERE w.series_id = %s AND w.date BETWEEN %s AND %s"
            " AND NOT w.date = ANY(%s::date[]) AND NOT EXISTS"
            " (SELECT 1 FROM prices p WHERE p.series_id = %s AND p.date = w.date) ORDER BY w.date",
            (WTI, first, last, list(blank), series),
        )
    ]


REGULAR_HOLIDAYS = {
    "New Year's Day", "Martin Luther King Jr. Day", "Washington's Birthday", "Good Friday",
    "Memorial Day", "Juneteenth National Independence Day", "Independence Day", "Labor Day",
    "Thanksgiving Day", "Christmas Day",
}  # fmt: skip


@cache
def _exchange_holidays(year: int) -> frozenset[date]:
    """The New York Stock Exchange's yearly holidays. No WTI price since 2019 falls on one.

    One-off closures (a day of mourning, a storm) are left out: oil may trade on those days, so
    each needs a look at FRED and a line in `wti_blank_days`.
    """
    closed = holidays_lib.financial_holidays("NYSE", years=year)
    return frozenset(d for d, n in closed.items() if n.split(" (")[0] in REGULAR_HOLIDAYS)


def _due(source: str, periods: list[date], cutoff: datetime) -> list[date]:
    return [p for p in periods if calendar.entry(source, p).available_at <= cutoff]


def _eia(series: str, have: dict[date, datetime], since: date, cutoff: datetime) -> Missing | None:
    due = _due("eia_wpsr", calendar.eia_periods(since, cutoff.date()), cutoff)
    holes = tuple(p for p in due if p not in have)
    return Missing("eia", series, holes) if holes else None


def _cot(series: str, have: dict[date, datetime], since: date, cutoff: datetime) -> Missing | None:
    known = have.keys() | calendar.overrides("cftc_cot").keys()

    def dated_monday(p: date) -> bool:
        """Weekly reports are for Tuesday, but CFTC sometimes dates one the Monday before."""
        return p.weekday() == 1 and p - timedelta(days=1) in known

    due = _due("cftc_cot", calendar.cot_periods(since, cutoff.date()), cutoff)
    holes = tuple(p for p in due if p not in have and not dated_monday(p))
    return Missing("cftc", series, holes) if holes else None


def _alfred(
    series: str, have: dict[date, datetime], since: date, cutoff: datetime
) -> Missing | None:
    cfg = config.sources()["alfred_macro"][series]
    never = set(cfg.get("never_published", []))
    last = max(have)
    holes, p = [], _first_period(since, cfg["frequency"])
    while p < last and p < cutoff.date():
        if p not in have and p not in never:
            holes.append(p)
        p = _next_period(p, cfg["frequency"])
    # A long wait counts only if nothing later is stored. The shutdown's late reports are stored,
    # with their real late dates, so nothing is missing there. (Without hindsight, `have` ends at
    # the cutoff, and this says "nothing new", as anyone would have said at the time.)
    newest = max(have.values())
    silent = cutoff - newest > MAX_SILENCE[cfg["frequency"]]
    if not holes and not silent:
        return None
    return Missing("alfred", series, tuple(holes), newest if silent else None)


def _fed(series: str, have: dict[date, datetime], since: date, cutoff: datetime) -> Missing | None:
    holes = tuple(d for d in calendar.fed_due(since, cutoff) if d not in have)
    newest = max(have.values())
    # Only if our list of meetings has run out: a listed one would be a named hole.
    silent = cutoff - newest > MAX_SILENCE["meeting"]
    return Missing("alfred", series, holes, newest if silent else None) if holes or silent else None


def _first_period(since: date, frequency: str) -> date:
    if frequency == "weekly_sat":
        return since + timedelta(days=(5 - since.weekday()) % 7)
    return period_of(since, frequency)[1]


def _next_period(period_end: date, frequency: str) -> date:
    step = {"monthly": 1, "weekly_sat": 7}[frequency]
    return period_of(period_end + timedelta(days=step), frequency)[1]
