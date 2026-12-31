"""One function per source: what could be known at as_of. The tools in server.py only call these.

Three checks on every row: the GATE filter in the query, Postgres row security behind it
(migration 006), and recheck() on what is about to be returned.
"""

from __future__ import annotations

import unicodedata
from datetime import UTC, date, datetime, timedelta

from gateway.cutoff import UNVERIFIED, UNVERIFIED_MIN_AGE, check_as_of, visible
from gateway.models import (
    FiveYearComparison,
    MacroNumber,
    NewsStory,
    PositionReport,
    Price,
    Result,
    SeriesStatus,
    StormBulletin,
    WeeklyNumber,
)
from ingest import calendar, config, missing
from ingest.models import FED
from ingest.news import stories
from ingest.sources import nhc
from ingest.timeutil import NY

# In every query on prices or evidence. Never build a query without it.
GATE = (
    "(available_at <= %(as_of)s AND (available_at_basis <> %(unverified)s"
    " OR available_at < %(old_enough)s))"
)
TITLE_CHARS, TEXT_CHARS = 300, 6000
LOOKBACK = timedelta(days=366)  # how far back a tool looks for reports that should be there


class Leak(RuntimeError):
    """A row from after the cutoff got past the query and the database. Return nothing."""


def _gate(as_of: datetime, **more) -> dict:
    old = as_of - UNVERIFIED_MIN_AGE
    return {"as_of": as_of, "unverified": UNVERIFIED, "old_enough": old, **more}


def recheck(result: Result) -> Result:
    for item in result.items:
        times = [item.available_at, getattr(item, "nearest_earlier_at", None)]
        if any(t and not visible(t, item.available_at_basis, result.as_of) for t in times):
            raise Leak(f"{type(item).__name__} from after the cutoff")
    return result


def clean(text: str | None, limit: int = TITLE_CHARS, lines: bool = False) -> str:
    """Untrusted text: no invisible or control characters, one line unless `lines`, cut."""
    out = "".join(c if c == "\n" or unicodedata.category(c)[0] != "C" else " " for c in text or "")
    if not lines:
        out = " ".join(out.split())
    return out if len(out) <= limit else out[:limit].rstrip() + " [cut]"


# --- prices ---------------------------------------------------------------------------------


def prices(conn, as_of: datetime, series: list[str], days: int) -> Result[Price]:
    day = check_as_of(as_of)
    wti_days = [
        r[0]
        for r in conn.execute(
            f"SELECT date FROM prices WHERE series_id = %(wti)s AND {GATE}"
            " ORDER BY date DESC LIMIT %(days)s",
            _gate(as_of, wti=missing.WTI, days=days),
        )
    ]
    if not wti_days:
        return Result(as_of=as_of, items=[], status=[
            SeriesStatus(series_id=s, status="not_loaded") for s in series])  # fmt: skip
    first = wti_days[-1]
    items = [
        Price(evidence_id=f"price:{s}:{d}", series_id=s, date=d, value=v, market_time=m,
              available_at=a, available_at_basis=b)
        for s, d, v, m, a, b in conn.execute(
            "SELECT series_id, date, value, market_time, available_at, available_at_basis"
            f" FROM prices WHERE series_id = ANY(%(series)s) AND date >= %(first)s AND {GATE}"
            " ORDER BY series_id, date",
            _gate(as_of, series=series, first=first),
        )
    ]  # fmt: skip
    late = config.load("fingerprint.yaml")["closes_after_cutoff"]
    status = []
    for s in series:
        last = missing.previous_price_day(conn, day) if s in late else day
        if s == missing.WTI:
            holes = missing.wti_prices(conn, first, day)
        else:
            holes = missing.series_holes(conn, s, first, last) if last else []
        note = f"no value for {', '.join(map(str, holes))}" if holes else None
        if s in late and not holes:
            note = f"closes after the cutoff, so {day}'s value is not public yet"
        status.append(SeriesStatus(series_id=s, status="not_loaded" if holes else "ok", note=note))
    notes = []
    if "DTWEXBGS" in series:
        notes.append(
            "The dollar index is published weekly and can be revised, so nobody saw this value on"
            " the day itself."
        )
    return Result(as_of=as_of, status=status, items=items, notes=notes)


# --- official releases ----------------------------------------------------------------------


def _withheld(source: str, as_of: datetime) -> list[date]:
    """Reports that were due by now, but recently and at a time nobody confirmed."""
    periods = calendar.eia_periods if source == "eia_wpsr" else calendar.cot_periods
    # A report describes a period some days before it comes out, or weeks after a shutdown.
    start = (as_of - UNVERIFIED_MIN_AGE - timedelta(days=60)).date()
    out = []
    for period in periods(start, as_of.date()):
        try:
            e = calendar.entry(source, period)
        except calendar.UntimeablePeriod:
            out.append(period)
            continue
        if e.available_at <= as_of and not visible(e.available_at, e.basis, as_of):
            out.append(period)
    return out


def _overdue(source: str, as_of: datetime) -> date | None:
    """The day the oldest report still waited for would normally have come out. During a shutdown
    our calendar knows the real, later date; the agent only hears that the normal one passed."""
    periods = calendar.eia_periods if source == "eia_wpsr" else calendar.cot_periods
    late = []
    for period in periods((as_of - LOOKBACK).date(), as_of.date()):
        try:
            e = calendar.entry(source, period)
        except calendar.UntimeablePeriod:
            continue
        if e.scheduled_at <= as_of < e.available_at:
            late.append(e.scheduled_at.astimezone(NY).date())
    return min(late, default=None)


def _release_status(
    conn,
    as_of: datetime,
    series: list[str],
    withheld: list[date],
    overdue: date | None = None,
    oldest: date | None = None,
) -> list[SeriesStatus]:
    since = (as_of - LOOKBACK).date()
    if oldest:  # what is returned may reach further back, and must not have a silent hole in it
        since = min(since, oldest)
    found = {m.series_id: m for m in missing.releases(conn, as_of, since=since, hindsight=False)}
    out = []
    for s in series:
        m = found.get(s)
        lost = [p for p in m.periods if p not in withheld] if m else []
        if lost or (m and not m.periods and not m.silent_since):
            dates = ", ".join(map(str, lost[-5:])) or "everything"
            more = f"; withheld: {', '.join(map(str, withheld))}" if withheld else ""
            row = ("not_loaded", f"due, but not available here: {dates}{more}")
        elif withheld:
            dates = ", ".join(map(str, withheld))
            row = ("withheld", f"release time never confirmed, too recent to use: {dates}")
        elif overdue:
            row = ("no_new_release", f"a report normally due on {overdue} is not out yet")
        elif m and m.silent_since:
            row = ("no_new_release", f"nothing new since {m.silent_since:%Y-%m-%d}")
        else:
            row = ("ok", None)
        out.append(SeriesStatus(series_id=s, status=row[0], note=row[1]))
    return out


def _same_week(week: date, years_back: int) -> date:
    """The Friday nearest to the same date in an earlier year. Never more than 3 days off."""
    year = week.year - years_back
    try:
        target = week.replace(year=year)
    except ValueError:  # 29 February
        target = date(year, 2, 28)
    ahead = (4 - target.weekday()) % 7
    return target + timedelta(days=ahead if ahead <= 3 else ahead - 7)


def _five_year(changes: dict[date, float], week: date) -> FiveYearComparison:
    past = [changes.get(_same_week(week, k)) for k in range(1, 6)]
    known = [c for c in past if c is not None]
    if len(known) < 5 or week not in changes:  # never an average of whatever happens to be there
        return FiveYearComparison(years_used=len(known))
    average = sum(known) / 5
    return FiveYearComparison(
        average_change=average, difference=changes[week] - average, years_used=5
    )


def inventories(conn, as_of: datetime, series: list[str], weeks: int) -> Result[WeeklyNumber]:
    check_as_of(as_of)
    cfg = config.sources()["eia_weekly"]
    rows: dict[str, list] = {s: [] for s in series}
    for r in conn.execute(
        "SELECT series_id, period_end, value, evidence_id, title, available_at, available_at_basis"
        " FROM evidence WHERE source = 'eia' AND series_id = ANY(%(series)s) AND value IS NOT NULL"
        f" AND {GATE} ORDER BY period_end",
        _gate(as_of, series=series),
    ):
        rows[r[0]].append(r)
    items = []
    for s in series:
        value = {r[1]: r[2] for r in rows[s]}
        week = timedelta(days=7)
        changes = {d: v - value[d - week] for d, v in value.items() if d - week in value}
        for _, end, v, evidence_id, title, at, basis in rows[s][-weeks:]:
            items.append(
                WeeklyNumber(
                    evidence_id=evidence_id, available_at=at, available_at_basis=basis,
                    series_id=s, title=title, week_ending=end, value=v, change=changes.get(end),
                    vs_five_year=_five_year(changes, end) if cfg[s].get("stock") else None,
                )
            )  # fmt: skip
    late = _overdue("eia_wpsr", as_of)
    status = _release_status(conn, as_of, series, _withheld("eia_wpsr", as_of), late)
    notes = ["Values are what EIA's database holds now, not guaranteed to be the first print."]
    return Result(as_of=as_of, status=status, items=items, notes=notes)


def positioning(conn, as_of: datetime, reports: int) -> Result[PositionReport]:
    check_as_of(as_of)
    rows = conn.execute(
        "SELECT evidence_id, available_at, available_at_basis, period_end, value, payload_json"
        f" FROM evidence WHERE source = 'cftc' AND series_id = %(series)s AND {GATE}"
        " ORDER BY period_end DESC LIMIT %(n)s",
        _gate(as_of, series=missing.COT_SERIES, n=reports + 1),
    ).fetchall()[::-1]
    fields = ("open_interest", "managed_money_long", "managed_money_short", "producer_long",
              "producer_short", "swap_long", "swap_short")  # fmt: skip
    items = []
    for i, (evidence_id, at, basis, period, net, payload) in enumerate(rows):
        before = rows[i - 1][4] if i else None
        if i or len(rows) <= reports:  # the extra, oldest row only serves the change
            items.append(
                PositionReport(
                    evidence_id=evidence_id, available_at=at, available_at_basis=basis,
                    as_of_date=period, managed_money_net=net,
                    managed_money_net_change=None if None in (net, before) else net - before,
                    **{f: payload.get(f) for f in fields},
                )
            )  # fmt: skip
    late = _overdue("cftc_cot", as_of)
    status = _release_status(conn, as_of, [missing.COT_SERIES], _withheld("cftc_cot", as_of), late)
    return Result(as_of=as_of, status=status, items=items)


def macro(conn, as_of: datetime, series: list[str], periods: int) -> Result[MacroNumber]:
    check_as_of(as_of)
    items = [
        MacroNumber(evidence_id=e, available_at=at, available_at_basis=b, series_id=s, title=t,
                    period_start=start, period_end=end, value=v, change=change)
        for e, at, b, s, t, start, end, v, change in conn.execute(
            "SELECT evidence_id, available_at, available_at_basis, series_id, title, period_start,"
            " period_end, value, change FROM (SELECT *, row_number() OVER"
            " (PARTITION BY series_id ORDER BY period_end DESC) AS n FROM (SELECT evidence_id,"
            " available_at, available_at_basis, series_id, title, period_start, period_end, value,"
            " (payload_json->>'change')::float8 AS change"
            " FROM evidence WHERE source = 'alfred' AND series_id = ANY(%(series)s)"
            f" AND value IS NOT NULL AND {GATE}) visible) numbered WHERE n <= %(periods)s"
            " ORDER BY series_id, period_end",
            _gate(as_of, series=series, periods=periods),
        )
    ]  # fmt: skip
    notes = ["Values are first releases. Later revisions are never included."]
    if FED in series:
        notes.append(
            "Fed decisions carry the day and time they were announced. What the market expected is"
            " not known here, so a change is not proof of a surprise."
        )
    oldest = min((i.period_end for i in items), default=None)
    status = _release_status(conn, as_of, series, [], oldest=oldest)
    return Result(as_of=as_of, status=status, items=items, notes=notes)


# --- news and storms ------------------------------------------------------------------------


def news(conn, as_of: datetime, limit: int) -> Result[NewsStory]:
    check_as_of(as_of)
    try:
        found = stories.candidates(conn, as_of)
    except stories.NewsNotReady:
        return Result(as_of=as_of, items=[], status=[
            SeriesStatus(series_id="gdelt", status="not_loaded",
                         note="news for this day was not prepared; this does not mean no news")
        ])  # fmt: skip
    items = [
        NewsStory(
            evidence_id=s["story_id"], available_at=s["available_at"],
            available_at_basis="gdelt_first_seen", title=clean(s["title"]), copies=s["articles"],
            outlets=s["outlets"], novelty=s["novelty"], nearest_earlier_id=s["nearest_story_id"],
            nearest_earlier_title=clean(s["nearest_title"]) if s["nearest_title"] else None,
            nearest_earlier_at=s["nearest_at"],
        )
        for s in found[:limit]
    ]  # fmt: skip
    return Result(
        as_of=as_of,
        status=[SeriesStatus(series_id="gdelt", status="ok")],
        items=items,
        notes=[
            f"Showing {len(items)} of {len(found)} stories, most copied first.",
            "Times are when the news index first saw a story, often an hour or more after it was"
            " published.",
        ],
    )


def storms(conn, as_of: datetime, storm: str | None) -> Result[StormBulletin]:
    """Bulletins that came out inside the day's window."""
    day = check_as_of(as_of)
    try:
        window, _ = stories.day_window(conn, day)
    except stories.NewsNotReady:
        return Result(as_of=as_of, items=[], status=[
            SeriesStatus(series_id="nhc", status="not_loaded",
                         note="the day's window is unknown; this does not mean no storms")
        ])  # fmt: skip
    first = window.start.astimezone(UTC).date()
    need = {
        first + timedelta(days=i) for i in range((as_of.astimezone(UTC).date() - first).days + 1)
    }
    have = {
        r[0]
        for r in conn.execute(
            "SELECT utc_day FROM source_loads WHERE source = 'nhc' AND filter_version = %s",
            (nhc.LOAD_RULE,),
        )
    }
    if lost := sorted(need - have):
        # Rows read by an older rule may have wrong text or times, so none are served.
        return Result(as_of=as_of, items=[], status=[
            SeriesStatus(series_id="nhc", status="not_loaded",
                         note=f"not loaded for {', '.join(map(str, lost))}; not the same as calm")
        ])  # fmt: skip
    # Yes or no, not how many: one that can't be dated may be on record for several days.
    unread = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM refused_bulletins WHERE source = 'nhc' AND leaves_gap"
        " AND possible_from <= %s AND utc_day >= %s)",
        (as_of, first),
    ).fetchone()[0]
    rows = conn.execute(
        "SELECT evidence_id, available_at, available_at_basis, series_id, title, value,"
        " payload_json FROM evidence WHERE source = 'nhc' AND available_at > %(start)s"
        f" AND (%(storm)s::text IS NULL OR series_id = %(storm)s) AND {GATE}"
        " ORDER BY available_at, payload_json->>'sent_time', evidence_id",
        _gate(as_of, start=window.start, storm=storm),
    ).fetchall()
    newest = {r[3]: r[0] for r in rows}  # the last one per storm wins
    items = [
        StormBulletin(
            evidence_id=e, available_at=at, available_at_basis=b, storm_id=s, title=clean(title),
            advisory=p["advisory"], correction=p.get("correction"), wind_mph=wind,
            latest=None if unread else newest[s] == e,
            headlines=[clean(h) for h in p.get("headlines", [])],
            text=clean(p.get("text"), TEXT_CHARS, lines=True) if newest[s] == e else None,
        )
        for e, at, b, s, title, wind, p in rows
    ]  # fmt: skip
    status = SeriesStatus(series_id="nhc", status="ok")
    if unread:
        status = SeriesStatus(series_id="nhc", status="incomplete",
                              note="at least one bulletin could not be used")  # fmt: skip
    notes = ["A correction that reuses its original's sent time is never shown, because nobody can"
             " tell when it was sent."]  # fmt: skip
    return Result(as_of=as_of, status=[status], items=items, notes=notes)
