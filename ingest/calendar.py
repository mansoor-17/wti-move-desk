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

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import cache

import holidays as holidays_lib

from ingest import config
from ingest.models import CalendarEntry
from ingest.timeutil import NY, WINDOW_CLOSE, et_to_utc, parse_hhmm, start_of_day_et

EIA_STANDARD = "10:30"  # Wednesday
EIA_SHIFTED = "12:00"  # Thursday in holiday weeks (EIA schedule page, 2026-2028 exceptions)


class UntimeablePeriod(ValueError):
    """No rule and no override says when this period was released.

    Its own type, because the callers' safe answer (refuse the row, or keep it as unverified) is
    wrong for a broken calendar file: that is a plain ValueError and must stop the run.
    """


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
        raise UntimeablePeriod(f"EIA weekly period must be a Friday, got {week_ending}")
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
            raise UntimeablePeriod(f"COT as-of {as_of} is not a Mon/Wed in the twice-weekly regime")
        target = as_of + timedelta(days=offsets[as_of.weekday()])
    else:
        # Weekly: as-of Tuesday (Monday when Tuesday is a holiday) -> Friday of the same week.
        if as_of.weekday() not in (0, 1):
            raise UntimeablePeriod(
                f"COT as-of {as_of} is not a Tue (or holiday Mon) in weekly regime"
            )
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


REQUIRED = {"period", "actual_et", "note"}
FLAGS = {"earlier_than_rule", "irregular_period"}


def _file(source: str) -> dict:
    """The calendar file, with its shape checked. A misspelt key would otherwise read as "no
    overrides", and rows would fall back to too-early rule times that look trusted."""
    name = OVERRIDE_FILES[source]
    data = config.load(name)
    if set(data) != {"rule_verified_from", "overrides"} or not isinstance(data["overrides"], list):
        raise ValueError(f"{name}: needs exactly rule_verified_from and a list called overrides")
    for item in data["overrides"]:
        if not REQUIRED <= set(item) <= REQUIRED | FLAGS:
            raise ValueError(f"{name}: override {item} has missing or unknown keys")
    return data


def _is_date(value) -> bool:
    return isinstance(value, date) and not isinstance(value, datetime)


def _normal_cot_date(period: date) -> bool:
    """Would CFTC normally use this as-of date? Stricter than cot_rule, which also accepts the
    odd real Monday (2020-12-21); for an override, a plain Monday is most likely a typo."""
    try:
        cot_rule(period)
    except UntimeablePeriod:
        return False
    weekly = period < config.sources()["cftc_cot"]["twice_weekly_from"]
    return not weekly or period.weekday() == 1 or is_holiday(period + timedelta(days=1))


def _flag(source: str, item: dict, name: str) -> bool:
    value = item.get(name, False)
    if not isinstance(value, bool):  # a quoted "false" would otherwise count as true
        raise ValueError(f"{source} override {item['period']}: {name} must be true/false")
    return value


@cache
def overrides(source: str) -> dict[date, tuple[datetime, str]]:
    """Verified exceptions, with guards so a typo can't silently move a release earlier."""
    items = _file(source)["overrides"]
    out: dict[date, tuple[datetime, str]] = {}
    for item in items:
        period = item["period"]
        # A quoted period would load as a string and silently never match: refuse it.
        if not _is_date(period):
            raise ValueError(f"{source} override period {period!r} must be an unquoted date")
        if period in out:
            raise ValueError(f"duplicate {source} override for {period}")
        actual = _parse_et(item["actual_et"])
        if actual < start_of_day_et(period):
            raise ValueError(f"{source} override for {period} is before the period itself")
        # An override for the wrong date is a likely typo, and a quiet one: the real row would keep
        # its too-early rule time. EIA weeks always end on a Friday; an odd COT date must be
        # declared.
        irregular = _flag(source, item, "irregular_period")
        if source == "eia_wpsr":
            if period.weekday() != 4:
                raise ValueError(f"{source} override period must be a Friday, got {period}")
            rule_at = eia_rule(period).scheduled_at
        elif _normal_cot_date(period):
            if irregular:
                raise ValueError(f"{source} {period} is a normal as-of date: drop irregular_period")
            rule_at = cot_rule(period).scheduled_at
        elif not irregular:
            raise ValueError(
                f"{source} override for {period} is not a normal as-of date; fix the date, or set"
                " irregular_period: true with a cited note if that is what happened"
            )
        else:  # no rule: two days is the fastest CFTC ever publishes
            release_et = config.sources()["cftc_cot"]["release_et"]
            rule_at = et_to_utc(period + timedelta(days=2), release_et)
        # Earlier than the rule is legitimate only when a notice says so (CFTC once moved a
        # backlog up); it must be declared, so a typo can't make data public too early.
        flag = _flag(source, item, "earlier_than_rule")
        if actual < rule_at and flag is not True:
            raise ValueError(
                f"{source} override for {period} is earlier than the rule; set"
                " earlier_than_rule: true with a cited note if that is really what happened"
            )
        out[period] = (actual, " ".join(str(item["note"]).split()))
    return out


def _unverified_case(source: str, period: date) -> bool:
    """Rule cases no cited source covers, even inside the verified period. Weeks that were confirmed
    one by one are overrides, so they never get here.

    Weekly COT regime: a week with a Monday holiday (the rule assumes no delay) or a Monday as-of
    date (Tuesday holiday). CFTC's 2027 schedule backs the Monday-holiday assumption only for the
    twice-weekly regime, not for the old weekly one.
    """
    if source != "cftc_cot" or period >= config.sources()["cftc_cot"]["twice_weekly_from"]:
        return False
    monday = period - timedelta(days=period.weekday())
    return period.weekday() == 0 or is_holiday(monday)


def rule_verified_from(source: str) -> date:
    value = _file(source)["rule_verified_from"]
    if not _is_date(value):
        raise ValueError(f"{OVERRIDE_FILES[source]}: rule_verified_from must be an unquoted date")
    return value


# --- Fed decisions --------------------------------------------------------------------------

FED_FILE = "calendars/fomc.yaml"
FED_CLOCK = "14:00"  # printed on every scheduled statement since 2019
FED_MAX_GAP = timedelta(days=60)  # longest gap between two statements since 2019: 56 days


@dataclass(frozen=True)
class FedDecision:
    day: date
    available_at: datetime
    upper: float  # the target range's upper limit, as the statement gives it
    note: str | None = None


@cache
def fed_decisions() -> tuple[FedDecision, ...]:
    """Every rate statement in the file, oldest first. This checks only its form; the loader checks
    each date and time against the Fed's own page (ingest/sources/fomc.py)."""
    data = config.load(FED_FILE)
    if set(data) != {"decisions", "planned"}:
        raise ValueError(f"{FED_FILE}: needs exactly decisions and planned")
    out: list[FedDecision] = []
    for item in data["decisions"]:
        if not {"date", "upper"} <= set(item) <= {"date", "upper", "at", "note"}:
            raise ValueError(f"{FED_FILE}: {item} has missing or unknown keys")
        day, upper = item["date"], item["upper"]
        if not _is_date(day) or not isinstance(upper, float) or not 0 < upper < 25:
            raise ValueError(f"{FED_FILE}: {item} needs an unquoted date and a rate like 4.25")
        if out and day <= out[-1].day:
            raise ValueError(f"{FED_FILE}: {day} is out of order or there twice")
        at = et_to_utc(day, item.get("at", FED_CLOCK))
        out.append(FedDecision(day, at, upper, item.get("note")))
    return tuple(out)


@cache
def fed_planned() -> tuple[date, ...]:
    """Coming meetings. One that has passed without moving to `decisions` counts as missing."""
    days = tuple(config.load(FED_FILE)["planned"])
    if not all(map(_is_date, days)) or list(days) != sorted({*days}):
        raise ValueError(f"{FED_FILE}: planned needs unquoted dates, in order, each once")
    if days and days[0] <= fed_decisions()[-1].day:
        raise ValueError(f"{FED_FILE}: planned {days[0]} isn't after the last decision")
    # A lost line would remove a real decision from the database, and nobody would hear of it.
    listed = [d.day for d in fed_decisions()] + list(days)
    for a, b in zip(listed, listed[1:], strict=False):
        if b - a > FED_MAX_GAP:
            raise ValueError(f"{FED_FILE}: nothing between {a} and {b}; is a line missing?")
    return days


def fed_due(since: date, cutoff: datetime) -> list[date]:
    """Decisions announced from `since` up to `cutoff`, including planned ones."""
    known = {d.day: d.available_at for d in fed_decisions()}
    known |= {day: et_to_utc(day, FED_CLOCK) for day in fed_planned()}
    return [day for day, at in known.items() if day >= since and at <= cutoff]


def validate() -> None:
    """Raise if any calendar file or setting is broken. Called before anything is fetched or
    changed, so a typo stops the run instead of quietly downgrading rows."""
    cot = config.sources()["cftc_cot"]
    if parse_hhmm(cot["release_et"]) <= WINDOW_CLOSE:
        raise ValueError("cftc_cot.release_et must be after the 14:30 window close (DESIGN.md §3)")
    if not _is_date(cot["twice_weekly_from"]) or cot["twice_weekly_from"].weekday() != 0:
        raise ValueError("cftc_cot.twice_weekly_from must be an unquoted date, and a Monday")
    for source in RULES:
        overrides(source)
        rule_verified_from(source)
    fed_decisions()
    fed_planned()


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
    except UntimeablePeriod:  # an irregular as-of date that only the override describes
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


def cot_periods(start: date, end: date) -> list[date]:
    cutover = config.sources()["cftc_cot"]["twice_weekly_from"]
    out, d = [], start
    while d <= end:
        if (d < cutover and d.weekday() == 1) or (d >= cutover and d.weekday() in (0, 2)):
            out.append(d)
        d += timedelta(days=1)
    out += [p for p in overrides("cftc_cot") if start <= p <= end and p not in out]
    return sorted(out)


def describe(e: CalendarEntry) -> str:
    when = e.available_at.astimezone(NY)
    return f"{e.source} {e.period} -> {when:%a %Y-%m-%d %H:%M} ET ({e.basis})"
