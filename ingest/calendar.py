"""Release calendars for sources whose APIs don't say when data was published (DESIGN.md §3).

Design: a RULE computes the scheduled release from the data's reference date plus US federal
holidays; a committed OVERRIDE file holds verified exceptions taken from the agencies' own
notices (holiday closures, the 2025 shutdown backlog, unplanned delays). An override wins.

Why not rule only: during the Oct-Nov 2025 shutdown CFTC published Tuesday data up to seven weeks
late. "Tuesday + 3 days" would have shown agents positions nobody could see yet (a leak).
Why not scrape the schedule pages each load: fragile HTML, impossible to test offline, and the
pages only list future dates; past exceptions disappear from them.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from functools import cache

import holidays as holidays_lib

from ingest import config
from ingest.models import CalendarEntry
from ingest.timeutil import NY, et_to_utc, start_of_day_et

EIA_STANDARD = "10:30"  # Wednesday
EIA_SHIFTED = "12:00"  # Thursday in holiday weeks (EIA schedule page, 2026-2028 exceptions)


@cache
def _federal(year: int) -> frozenset[date]:
    days = set(holidays_lib.US(years=year).keys())
    # The day after Thanksgiving isn't a federal holiday, but CFTC treats that week as a holiday
    # week (e.g. as-of 2025-11-25 was due Mon 2025-12-01 in CFTC's own schedule).
    for d in list(days):
        if d.month == 11 and d.weekday() == 3 and 22 <= d.day <= 28:  # Thanksgiving
            days.add(d + timedelta(days=1))
    return frozenset(days)


def is_holiday(d: date) -> bool:
    return d in _federal(d.year)


def next_business_day(d: date) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5 or is_holiday(d):
        d += timedelta(days=1)
    return d


# --- Rules ----------------------------------------------------------------------------------


def eia_rule(week_ending: date) -> CalendarEntry:
    """Week ending Friday -> Wed 10:30 ET; a federal holiday Mon-Wed that week -> Thu 12:00 ET."""
    if week_ending.weekday() != 4:
        raise ValueError(f"EIA weekly period must be a Friday, got {week_ending}")
    monday = week_ending + timedelta(days=3)
    wednesday = monday + timedelta(days=2)
    if any(is_holiday(monday + timedelta(days=i)) for i in range(3)):
        when, note = et_to_utc(wednesday + timedelta(days=1), EIA_SHIFTED), "holiday week: Thu"
    else:
        when, note = et_to_utc(wednesday, EIA_STANDARD), None
    return CalendarEntry(
        source="eia_wpsr",
        period=week_ending,
        scheduled_at=when,
        basis="release_calendar_rule",
        note=note,
    )


def cot_rule(as_of: date) -> CalendarEntry:
    cfg = config.sources()["cftc_cot"]
    release_et = cfg["release_et"]
    twice_weekly_from: date = cfg["twice_weekly_from"]

    if as_of >= twice_weekly_from:
        # Mon data -> Wed, Wed data -> Fri. Anything else is unknown: refuse rather than guess.
        offsets = {0: 2, 2: 2}
        if as_of.weekday() not in offsets:
            raise ValueError(f"COT as-of {as_of} is not a Mon/Wed in the twice-weekly regime")
        target = as_of + timedelta(days=offsets[as_of.weekday()])
    else:
        # Weekly: as-of Tuesday (Monday when Tuesday is a holiday) -> Friday of the same week.
        if as_of.weekday() not in (0, 1):
            raise ValueError(f"COT as-of {as_of} is not a Tue (or holiday Mon) in weekly regime")
        target = as_of + timedelta(days=4 - as_of.weekday())

    # Processing days are the ones after the normal as-of day; a Tuesday holiday that moved the
    # as-of date to Monday doesn't delay Friday (CFTC 9138-25: as-of 2025-11-10 due Fri 11-14).
    first = as_of + timedelta(days=1)
    if as_of < twice_weekly_from:
        first = max(first, as_of + timedelta(days=2 - as_of.weekday()))  # Wednesday
    between = [first + timedelta(days=i) for i in range((target - first).days + 1)]
    note = None
    if any(is_holiday(d) for d in between):
        target, note = next_business_day(target), "holiday week: next business day"
    return CalendarEntry(
        source="cftc_cot",
        period=as_of,
        scheduled_at=et_to_utc(target, release_et),
        basis="release_calendar_rule",
        note=note,
    )


RULES = {"eia_wpsr": eia_rule, "cftc_cot": cot_rule}
OVERRIDE_FILES = {"eia_wpsr": "calendars/eia_wpsr.yaml", "cftc_cot": "calendars/cftc_cot.yaml"}


# --- Overrides ------------------------------------------------------------------------------


def _parse_et(value: str) -> datetime:
    day, clock = value.split(" ")
    return et_to_utc(date.fromisoformat(day), clock)


@cache
def overrides(source: str) -> dict[date, tuple[datetime, str]]:
    """Verified exceptions, with guards so a typo can't silently move a release earlier."""
    items = config.load(OVERRIDE_FILES[source]).get("overrides", [])
    out: dict[date, tuple[datetime, str]] = {}
    for item in items:
        period = item["period"]
        # A quoted period would load as a string and silently never match: refuse it.
        if not isinstance(period, date) or isinstance(period, datetime):
            raise ValueError(f"{source} override period {period!r} must be an unquoted date")
        if period in out:
            raise ValueError(f"duplicate {source} override for {period}")
        actual = _parse_et(item["actual_et"])
        if actual < start_of_day_et(period):
            raise ValueError(f"{source} override for {period} is before the period itself")
        try:
            rule_at = RULES[source](period).scheduled_at
        except ValueError:
            rule_at = None
        # Earlier than the rule is legitimate only when a notice says so (CFTC once moved a
        # backlog up); it must be declared, so a typo can't make data public too early.
        flag = item.get("earlier_than_rule", False)
        if not isinstance(flag, bool):  # a quoted "false" would otherwise count as true
            raise ValueError(f"{source} override {period}: earlier_than_rule must be true/false")
        if rule_at is not None and actual < rule_at and flag is not True:
            raise ValueError(
                f"{source} override for {period} is earlier than the rule; set"
                " earlier_than_rule: true with a cited note if that is really what happened"
            )
        out[period] = (actual, " ".join(str(item["note"]).split()))
    return out


def _unverified_case(source: str, period: date) -> bool:
    """Rule cases no cited source covers, even inside the verified period.

    Weekly COT regime: a week with a Monday holiday (the rule assumes no delay) or a Monday as-of
    date (Tuesday holiday). CFTC's 2027 schedule backs the Monday-holiday assumption only for the
    twice-weekly regime, not for the old weekly one.
    """
    if source != "cftc_cot" or period >= config.sources()["cftc_cot"]["twice_weekly_from"]:
        return False
    monday = period - timedelta(days=period.weekday())
    return period.weekday() == 0 or is_holiday(monday)


def rule_verified_from(source: str) -> date:
    value = config.load(OVERRIDE_FILES[source]).get("rule_verified_from")
    if not isinstance(value, date):
        raise ValueError(f"{OVERRIDE_FILES[source]}: rule_verified_from must be an unquoted date")
    return value


def entry(source: str, period: date) -> CalendarEntry:
    """The release for one period: the rule, replaced by a verified override when one exists.

    A rule result for a period before the rule was checked against the agency's archive is
    labelled `release_calendar_rule_unverified`: still stored (the 5-year baseline needs it),
    but later phases can refuse to run any day that depends on it.
    """
    ov = overrides(source).get(period)
    if ov is None:
        e = RULES[source](period)
        if period < rule_verified_from(source) or _unverified_case(source, period):
            e = e.model_copy(update={"basis": "release_calendar_rule_unverified"})
        return e
    actual, note = ov
    try:
        scheduled = RULES[source](period).scheduled_at
    except ValueError:  # e.g. an irregular as-of weekday that only the override describes
        scheduled = actual
    return CalendarEntry(
        source=source,
        period=period,
        scheduled_at=scheduled,
        actual_at=actual,
        basis="release_calendar_override",
        note=note,
    )


def eia_periods(start: date, end: date) -> list[date]:
    d = start + timedelta(days=(4 - start.weekday()) % 7)
    out = []
    while d <= end:
        out.append(d)
        d += timedelta(days=7)
    return out


def describe(e: CalendarEntry) -> str:
    when = e.available_at.astimezone(NY)
    return f"{e.source} {e.period} -> {when:%a %Y-%m-%d %H:%M} ET ({e.basis})"
