"""`ingest` command line: migrate, calendar, load, status.

`status` is a developer tool that reads the database directly. It shows what was public before
the window, what arrived inside it and what came after, all labelled. It is NOT an agent tool:
agents only ever see evidence through the Phase 3 gateway, which hides everything after as_of.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, date, datetime, timedelta

from ingest import calendar, config, db, missing
from ingest.models import FED, CalendarEntry
from ingest.timeutil import NY, Window, previous_weekday, window_for

NEWS = ("gdelt", "nhc", "news")  # loaded by UTC day; "news" is both
LONG_AGO = date(2019, 1, 1)  # default start for the Phase 1 sources


# --- status ---------------------------------------------------------------------------------


def window_from_db(conn, day: date) -> tuple[Window, str]:
    if prev := missing.previous_price_day(conn, day):
        return window_for(day, prev), f"previous WTI trading day from prices ({prev})"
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
    if holes := missing.wti_prices(conn, w.prev_trading_day, day - timedelta(days=1)):
        out.append(f"  WRONG WINDOW: WTI price missing for {', '.join(map(str, holes))}")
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
        if source == "alfred":  # daily Fed rates from before FED_DECISION are stored but unused
            series_ids = [s for s in series_ids if s in config.sources()["alfred_macro"]]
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

    out += news_lines(conn, w)
    out += missing_lines(missing.releases(conn, w.end))

    counts = conn.execute(
        "SELECT 'prices', count(*) FROM prices UNION ALL"
        " SELECT source, count(*) FROM evidence GROUP BY source UNION ALL"
        " SELECT 'calendar:' || source, count(*) FROM release_calendar GROUP BY source"
    ).fetchall()
    out.append("")
    out.append("rows stored: " + ", ".join(f"{k}={v}" for k, v in counts))
    out += calendar_lines(db.check_calendar(conn))
    return "\n".join(out)


def missing_lines(found: list[missing.Missing]) -> list[str]:
    out = ["", "== official releases and WTI prices due by as_of but not stored =="]
    return out + ([f"  {m}" for m in found] or ["  none"])


def calendar_lines(c: db.CalendarCheck) -> list[str]:
    out = ["calendar check: " + ("OK" if c.ok else "PROBLEMS  <-- run `ingest calendar` to fix")]
    for n, what in (
        (c.early, "rows public EARLIER than the calendar files say (would leak)"),
        (c.overtrusted, "rows with a more trusted label than the calendar files give"),
        (c.missing, "rows with no stored calendar entry"),
        (c.stale, "stored calendar entries that no longer match the calendar files"),
        (c.unlisted, "Fed decisions that are not in config/calendars/fomc.yaml"),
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


def build_calendar(start: date, end: date) -> list[CalendarEntry]:
    entries = [calendar.entry("eia_wpsr", p) for p in calendar.eia_periods(start, end)]
    entries += [calendar.entry("cftc_cot", p) for p in calendar.cot_periods(start, end)]
    return entries


def update_calendar(conn, start: date, end: date) -> tuple[list[CalendarEntry], db.LoadStats]:
    """Store the calendar and restamp rows in ONE transaction, so a crash can't leave rows with
    times the stored calendar already contradicts."""
    entries = build_calendar(start, end)
    db.upsert_calendar(conn, entries, commit=False)
    return entries, db.restamp(conn)  # restamp commits


def cmd_load(conn, what: str, start: date, end: date) -> None:
    calendar.validate()  # a broken calendar file stops the run before anything is fetched
    # First what is already stored: if a download fails later, a corrected mistake is still gone.
    print(f"restamp  {db.restamp(conn)}")
    src = config.sources()
    if what in ("fred", "all"):
        from ingest.sources import fred

        for s in src["fred_prices"]:
            print(f"fred   {s:<24} {db.insert_prices(conn, fred.load(s, start, end))}")
    if what in ("alfred", "all"):
        from ingest.sources import alfred, fomc

        for s in src["alfred_macro"]:
            if s == FED:
                stored = conn.execute(
                    "SELECT evidence_id, available_at FROM evidence WHERE series_id = %s", (FED,)
                ).fetchall()
                rows, waiting = fomc.load(start, end, set(stored))
            else:
                rows, waiting = alfred.load(s, start, end), []
            print(f"alfred {s:<24} {db.insert_evidence(conn, rows)}")
            for day in waiting:
                print(f"  NOT STORED YET (ALFRED has no rate for it, load again later): {day}")
    if what in ("eia", "all"):
        from ingest.sources import eia

        for s in src["eia_weekly"]:
            print(f"eia    {s:<24} {db.insert_evidence(conn, eia.load(s, start, end))}")
    if what in ("cot", "all"):
        from ingest.sources import cot

        rows, refused, doubted = cot.load(start, end)
        stats = db.insert_cot(conn, rows, doubted)
        print(f"cftc   {'067651':<24} {stats} refused={len(refused)}")
        for r in refused:
            print(f"  REFUSED (release time not known for sure, not guessed): {r}")
    print(f"restamp  {update_calendar(conn, start, end)[1]}")


def load_gdelt(conn, start: date, end: date) -> None:
    """Day by day. Each finished day is committed, so a stopped run resumes where it was."""
    from ingest.news import filter as oil_filter
    from ingest.sources import gdelt

    client = gdelt.make_client()
    for i in range((end - start).days + 1):
        day = start + timedelta(days=i)
        if db.news_day_loaded(conn, "gdelt", day, oil_filter.version()):
            print(f"gdelt  {day}  already loaded")
            continue
        stats, batches = gdelt.load_day(conn, client, day)
        gap = "" if batches == gdelt.FULL_DAY else f"  <-- GDELT has only {batches} of 96 batches"
        print(f"gdelt  {day}  {stats}{gap}", flush=True)
    print(f"BigQuery this month: {db.bigquery_bytes_this_month(conn) / 1e9:.1f} GB logged")


def load_nhc(conn, start: date, end: date) -> bool:
    """False when the archive can't be reached: storms are then seen through GDELT only."""
    from ingest.sources import nhc

    try:
        stats, refused = nhc.load(conn, start, end)
    except nhc.ArchiveUnavailable as e:
        print(f"nhc    NOT LOADED for {start}..{end}: {e}")
        print("       Falling back to GDELT news only for storms (DESIGN.md §3). Re-run later.")
        return False
    print(f"nhc    {start}..{end}  {stats} refused={len(refused)}")
    for r in refused:
        print(f"  REFUSED (time can't be trusted, not guessed): {r.reason}")
    return True


def cmd_load_news(conn, what: str, start: date, end: date) -> int:
    if what in ("gdelt", "news"):
        load_gdelt(conn, start, end)
    ok = load_nhc(conn, start, end) if what in ("nhc", "news") else True
    return 0 if ok or what == "news" else 1  # with GDELT loaded, a missing NHC is not a failure


def news_lines(conn, w: Window) -> list[str]:
    """Is the day's news complete? "Not loaded" must never look like "nothing happened"."""
    from ingest.news import filter as oil_filter
    from ingest.news import stories
    from ingest.sources import nhc

    rule = {"gdelt": oil_filter.version(), "nhc": nhc.LOAD_RULE}
    out = ["", "== news =="]
    n_days = (w.end.date() - w.start.date()).days + 1
    need = [w.start.date() + timedelta(days=i) for i in range(n_days)]
    for source, what in (("gdelt", "articles"), ("nhc", "hurricane bulletins")):
        have = dict(
            conn.execute(
                "SELECT utc_day, batches_seen FROM source_loads WHERE source = %s"
                " AND utc_day = ANY(%s) AND filter_version = %s",
                (source, need, rule[source]),
            ).fetchall()
        )
        n = conn.execute(
            "SELECT count(*) FROM evidence WHERE source = %s AND available_at > %s"
            " AND available_at <= %s",
            (source, w.start, w.end),
        ).fetchone()[0]
        line = f"  {source:<6} {n} {what} in the window"
        if missing := [str(d) for d in need if d not in have]:
            line += f"  <-- NOT LOADED for {', '.join(missing)} (UTC)"
        if short := [f"{d} ({b}/96)" for d, b in sorted(have.items()) if b is not None and b < 96]:
            line += f"  <-- GDELT was partly down: {', '.join(short)}"
        out.append(line)
    try:
        out.append(f"  stories {len(stories.candidates(conn, w.end))} candidates")
    except stories.NewsNotReady as e:
        out.append(f"  stories NOT READY: {e} (`ingest news --date {w.day}`)")
    return out


def news_report(conn, day: date, top: int) -> str:
    from ingest.news import stories

    build = conn.execute(
        "SELECT window_start, as_of, lookback_start, articles FROM news_builds WHERE day = %s",
        (day,),
    ).fetchone()
    start, as_of, since, n = build
    found = stories.candidates(conn, as_of)
    out = [
        f"WTI Move Desk — news stories for {day} ({day:%A})",
        f"  window  {_fmt(start)} -> as_of {_fmt(as_of)}",
        f"  read    {n} articles since {_fmt(since)}; nothing after as_of",
        f"  found   {len(found)} candidate stories first seen inside the window",
        "",
        "copies outlets novelty  first seen (ET)  story",
    ]
    for s in found[:top]:
        out.append(
            f"{s['articles']:>6} {s['outlets']:>7} {s['novelty']:>7.2f}"
            f"  {s['available_at'].astimezone(NY):%a %d %b %H:%M}  {s['title'][:90]}"
        )
        if s["nearest_at"] and s["novelty"] < 0.3:
            out.append(
                f"{'':>23}  {s['nearest_at'].astimezone(NY):%a %d %b %H:%M}"
                f"    earlier: {s['nearest_title'][:80]}"
            )
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ingest", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="apply SQL migrations")
    c = sub.add_parser("calendar", help="build and store the EIA/CFTC release calendars")
    lo = sub.add_parser("load", help="fetch a source and store rows with available_at")
    lo.add_argument("what", choices=["fred", "alfred", "eia", "cot", "all", *NEWS],
                    help="all = Phase 1 sources; news = gdelt + nhc")  # fmt: skip
    for sp in (c, lo):
        sp.add_argument("--start", type=date.fromisoformat, default=LONG_AGO)
        sp.add_argument("--end", type=date.fromisoformat, default=date.today())
    st = sub.add_parser("status", help="rows per source around a day's window")
    st.add_argument("--date", type=date.fromisoformat, required=True)
    nw = sub.add_parser("news", help="group a day's news into stories, as seen at 14:30 ET")
    nw.add_argument("--date", type=date.fromisoformat, required=True)
    nw.add_argument("--top", type=int, default=25, help="how many stories to print")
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
        elif args.cmd == "load" and args.what in NEWS:
            if args.start == LONG_AGO:
                p.error("news needs --start (each GDELT day uses about 0.65 GB of BigQuery)")
            return cmd_load_news(conn, args.what, args.start, args.end)
        elif args.cmd == "load":
            cmd_load(conn, args.what, args.start, args.end)
        elif args.cmd == "news":
            from ingest.news import stories

            if args.date >= config.load("eval_days.yaml")["test_window_opens"]:
                print(f"WARNING: {args.date} could be a test day. Don't tune anything on it.\n")
            stories.build_day(conn, args.date)
            print(news_report(conn, args.date, args.top))
        elif args.cmd == "status":
            print(status_report(conn, args.date))
    return 0


if __name__ == "__main__":
    sys.exit(main())
