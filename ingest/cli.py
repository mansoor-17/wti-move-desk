"""`ingest` command line: migrate, calendar, load, status.

`status` is a developer tool that reads the database directly. It shows what was public before
the window, what arrived inside it and what came after, all labelled. It is NOT an agent tool:
agents only ever see evidence through the Phase 3 gateway, which hides everything after as_of.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, date, datetime, timedelta

from ingest import calendar, config, db
from ingest.models import CalendarEntry
from ingest.timeutil import NY, Window, previous_weekday, window_for

WTI = "DCOILWTICO"


# --- status ---------------------------------------------------------------------------------


def window_from_db(conn, day: date) -> tuple[Window, str]:
    row = conn.execute(
        "SELECT max(date) FROM prices WHERE series_id = %s AND date < %s", (WTI, day)
    ).fetchone()
    if row and row[0]:
        return window_for(day, row[0]), f"previous WTI trading day from prices ({row[0]})"
    prev = previous_weekday(day)
    return window_for(day, prev), "no WTI prices loaded: previous weekday used (holidays ignored)"


def _fmt(ts: datetime) -> str:
    return f"{ts.astimezone(UTC):%Y-%m-%d %H:%MZ} ({ts.astimezone(NY):%a %H:%M ET})"


def _fmt_val(v) -> str:
    return "—" if v is None else f"{v:,.4g}" if abs(v) < 1000 else f"{v:,.0f}"


def status_report(conn, day: date) -> str:
    w, how = window_from_db(conn, day)
    out = [f"WTI Move Desk — ingest status for {day} ({day:%A})", f"window ({how}):"]
    out += ["  " + line for line in w.describe()]
    out.append(f"  as_of = {_fmt(w.end)}")
    out.append("")
    out.append("Legend: BEFORE = public before the window opened · IN = became public inside")
    out.append("the window (<= as_of) · AFTER = first release after as_of (invisible to agents)")

    # Prices: one row per series, per phase.
    out.append("")
    out.append("== prices (FRED, market time) ==")
    hdr = f"  {'series':<12} {'phase':<6} {'date':<10} {'value':>10}  available_at · basis"
    out.append(hdr)
    for series in config.sources()["fred_prices"]:
        _phase_rows(
            out,
            conn,
            "SELECT date, date, value, available_at, available_at_basis FROM prices"
            " WHERE series_id = %s",
            (series,),
            series,
            w,
        )

    for source, label in (
        ("eia", "EIA weekly petroleum (release calendar)"),
        ("cftc", "CFTC COT disaggregated, WTI (release calendar)"),
        ("alfred", "ALFRED macro first releases (vintage date + release time)"),
    ):
        out.append("")
        out.append(f"== {source}: {label} ==")
        out.append(
            f"  {'series':<22} {'phase':<6} {'period':<10} {'value':>10}  available_at · basis"
        )
        series_ids = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT series_id FROM evidence WHERE source = %s ORDER BY 1", (source,)
            )
        ]
        if not series_ids:
            out.append("  (no rows loaded)")
        for series in series_ids:
            _phase_rows(
                out,
                conn,
                "SELECT period_start, period_end, value, available_at, available_at_basis"
                " FROM evidence WHERE source = %s AND series_id = %s",
                (source, series),
                series,
                w,
                width=22,
            )

    counts = conn.execute(
        "SELECT 'prices', count(*) FROM prices UNION ALL"
        " SELECT source, count(*) FROM evidence GROUP BY source UNION ALL"
        " SELECT 'calendar:' || source, count(*) FROM release_calendar GROUP BY source"
    ).fetchall()
    out.append("")
    out.append("rows stored: " + ", ".join(f"{k}={v}" for k, v in counts))
    out += calendar_lines(db.check_calendar(conn))
    return "\n".join(out)


def calendar_lines(c: db.CalendarCheck) -> list[str]:
    out = ["calendar check: " + ("OK" if c.ok else "PROBLEMS  <-- run `ingest calendar` to fix")]
    for n, what in (
        (c.early, "rows public EARLIER than the calendar files say (would leak)"),
        (c.overtrusted, "rows with a more trusted label than the calendar files give"),
        (c.missing, "rows with no stored calendar entry"),
        (c.stale, "stored calendar entries that no longer match the calendar files"),
    ):
        if n:
            out.append(f"  {n} {what}")
    if c.untimeable:
        out.append(
            f"  note: {c.untimeable} rows the calendar can't time; kept only as unverified"
            " (needs a cited override, not a re-run)"
        )
    if c.later:
        out.append(
            f"  note: {c.later} rows public LATER than the calendar files say; safe, but check"
            " that no override was removed by mistake"
        )
    return out


def _phase_rows(out, conn, base_sql, key, series, w: Window, width: int = 12) -> None:
    queries = (
        ("BEFORE", " AND available_at <= %s ORDER BY available_at DESC LIMIT 1", w.start),
        ("IN", " AND available_at > %s AND available_at <= %s ORDER BY available_at", None),
        ("AFTER", " AND available_at > %s ORDER BY available_at LIMIT 1", w.end),
    )
    for phase, tail, bound in queries:
        params = (*key, w.start, w.end) if bound is None else (*key, bound)
        for _p_start, p_end, value, avail, basis in conn.execute(base_sql + tail, params):
            out.append(
                f"  {series:<{width}} {phase:<6} {p_end!s:<10} {_fmt_val(value):>10}"
                f"  {_fmt(avail)} · {basis}"
            )


# --- commands -------------------------------------------------------------------------------


def cot_periods(start: date, end: date) -> list[date]:
    cutover = config.sources()["cftc_cot"]["twice_weekly_from"]
    out, d = [], start
    while d <= end:
        if (d < cutover and d.weekday() == 1) or (d >= cutover and d.weekday() in (0, 2)):
            out.append(d)
        d += timedelta(days=1)
    out += [p for p in calendar.overrides("cftc_cot") if start <= p <= end and p not in out]
    return sorted(out)


def build_calendar(start: date, end: date) -> list[CalendarEntry]:
    entries = [calendar.entry("eia_wpsr", p) for p in calendar.eia_periods(start, end)]
    entries += [calendar.entry("cftc_cot", p) for p in cot_periods(start, end)]
    return entries


def update_calendar(conn, start: date, end: date) -> tuple[list[CalendarEntry], db.LoadStats]:
    """Store the calendar and restamp rows in ONE transaction, so a crash can't leave rows with
    times the stored calendar already contradicts."""
    entries = build_calendar(start, end)
    db.upsert_calendar(conn, entries, commit=False)
    return entries, db.restamp(conn)  # restamp commits


def cmd_load(conn, what: str, start: date, end: date) -> None:
    calendar.validate()  # a broken calendar file stops the run before anything is fetched
    src = config.sources()
    if what in ("fred", "all"):
        from ingest.sources import fred

        for s in src["fred_prices"]:
            print(f"fred   {s:<24} {db.insert_prices(conn, fred.load(s, start, end))}")
    if what in ("alfred", "all"):
        from ingest.sources import alfred

        for s in src["alfred_macro"]:
            print(f"alfred {s:<24} {db.insert_evidence(conn, alfred.load(s, start, end))}")
    if what in ("eia", "all"):
        from ingest.sources import eia

        for s in src["eia_weekly"]:
            print(f"eia    {s:<24} {db.insert_evidence(conn, eia.load(s, start, end))}")
    if what in ("cot", "all"):
        from ingest.sources import cot

        rows, refused = cot.load(start, end)
        print(f"cftc   {'067651':<24} {db.insert_evidence(conn, rows)} refused={len(refused)}")
        for r in refused:
            print(f"  REFUSED (no known release time, not guessed): {r}")
    print(f"restamp  {update_calendar(conn, start, end)[1]}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ingest", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="apply SQL migrations")
    c = sub.add_parser("calendar", help="build and store the EIA/CFTC release calendars")
    lo = sub.add_parser("load", help="fetch a source and store rows with available_at")
    lo.add_argument("what", choices=["fred", "alfred", "eia", "cot", "all"])
    for sp in (c, lo):
        sp.add_argument("--start", type=date.fromisoformat, default=date(2019, 1, 1))
        sp.add_argument("--end", type=date.fromisoformat, default=date.today())
    st = sub.add_parser("status", help="rows per source around a day's window")
    st.add_argument("--date", type=date.fromisoformat, required=True)
    args = p.parse_args(argv)

    with db.connect() as conn:
        if args.cmd == "migrate":
            applied = db.migrate(conn)
            print("applied: " + (", ".join(applied) or "nothing (up to date)"))
        elif args.cmd == "calendar":
            entries, stats = update_calendar(conn, args.start, args.end)
            overridden = [e for e in entries if e.basis == "release_calendar_override"]
            print(f"stored {len(entries)} calendar entries ({len(overridden)} verified overrides)")
            print(f"restamped stored rows: {stats}")
            for e in overridden:
                print("  " + calendar.describe(e))
        elif args.cmd == "load":
            cmd_load(conn, args.what, args.start, args.end)
        elif args.cmd == "status":
            print(status_report(conn, args.date))
    return 0


if __name__ == "__main__":
    sys.exit(main())
