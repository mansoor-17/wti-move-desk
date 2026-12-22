"""Time conventions (DESIGN.md §2.1, §3).

Everything is stored in UTC. Clock times quoted by agencies and exchanges are New York local
times, so they are converted with the IANA zone `America/New_York`, which knows daylight saving.

Times that don't exist (02:30 on the spring-forward Sunday) or that happen twice (01:30 on the
fall-back Sunday) raise instead of guessing: a silent one-hour error is a look-ahead leak waiting
to happen.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
RIYADH = ZoneInfo("Asia/Riyadh")
WINDOW_CLOSE = time(14, 30)  # CME WTI settlement, America/New_York (config/pit.yaml)


class AmbiguousLocalTime(ValueError):
    """The local time doesn't exist, or exists twice, on that date."""


def parse_hhmm(value: str | time) -> time:
    if isinstance(value, time):
        return value
    hh, mm = value.split(":")
    return time(int(hh), int(mm))


def et_to_utc(day: date, clock: str | time) -> datetime:
    """New York wall-clock time on `day` -> aware UTC datetime. Raises on DST gaps/overlaps."""
    t = parse_hhmm(clock)
    naive = datetime.combine(day, t)
    first = naive.replace(tzinfo=NY, fold=0)
    second = naive.replace(tzinfo=NY, fold=1)
    # A nonexistent time doesn't survive a round trip through UTC.
    if first.astimezone(UTC).astimezone(NY).replace(tzinfo=None) != naive:
        raise AmbiguousLocalTime(f"{naive} does not exist in America/New_York (DST spring-forward)")
    # An existing time with two possible offsets happens twice.
    if first.utcoffset() != second.utcoffset():
        raise AmbiguousLocalTime(f"{naive} is ambiguous in America/New_York (DST fall-back)")
    return first.astimezone(UTC)


def ensure_utc(dt: datetime) -> datetime:
    """Reject naive datetimes; normalise aware ones to UTC."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("naive datetime: timezone required (store UTC)")
    return dt.astimezone(UTC)


def start_of_day_et(day: date) -> datetime:
    """00:00 New York time on `day`, in UTC. Never ambiguous (US DST switches at 02:00)."""
    return et_to_utc(day, time(0, 0))


@dataclass(frozen=True)
class Window:
    """Day T's move: settlement(T-1) 14:30 ET -> settlement(T) 14:30 ET (DESIGN.md §2.1)."""

    day: date
    prev_trading_day: date
    start: datetime  # UTC
    end: datetime  # UTC == as_of for day T

    def describe(self) -> list[str]:
        lines = []
        for label, tz in (("ET", NY), ("UTC", UTC), ("Riyadh", RIYADH)):
            s, e = self.start.astimezone(tz), self.end.astimezone(tz)
            lines.append(f"{label:>6}: {s:%a %Y-%m-%d %H:%M} -> {e:%a %Y-%m-%d %H:%M}")
        return lines


def window_for(day: date, prev_trading_day: date) -> Window:
    """Window for `day`, given the previous WTI trading day (from price rows, not a holiday lib).

    Monday's window therefore spans the weekend; after a holiday it spans the holiday too.
    """
    if prev_trading_day >= day:
        raise ValueError("prev_trading_day must be before day")
    return Window(
        day=day,
        prev_trading_day=prev_trading_day,
        start=et_to_utc(prev_trading_day, WINDOW_CLOSE),
        end=et_to_utc(day, WINDOW_CLOSE),
    )


def previous_weekday(day: date) -> date:
    """Fallback when no price rows exist: the previous Mon-Fri date (ignores holidays)."""
    d = day - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d
