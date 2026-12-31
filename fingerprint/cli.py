"""`fingerprint show --date 2026-03-05`: the day's pattern, as a table or JSON."""

from __future__ import annotations

import argparse
import sys
from datetime import date

from fingerprint.compute import Fingerprint, Move
from fingerprint.reader import DayNotReady, fingerprint
from gateway.cutoff import DayRefused


def _row(name: str, m: Move, unit: str) -> str:
    if m.z is None:
        return f"  {name:<16} unknown: {m.reason}"
    return f"  {name:<16} {m.change:+9.4f} {unit:<3} {m.usual_size:9.4f} {m.z:+9.4f}"


def report(f: Fingerprint) -> str:
    out = [f"Fingerprint for {f.day} ({f.day:%A}), previous trading day {f.previous_day}", ""]
    out.append(f"  {'':<16} {'change':>9}     {'usual':>9} {'z':>9}")
    out += [_row(name, m, "%") for name, m in f.moves.items()]
    out += [_row("wti_minus_brent", f.wti_minus_brent, "pp"), ""]
    for name, flag in f.flags.items():
        value = "unknown" if flag.value is None else "yes" if flag.value else "no"
        out.append(f"  {name:<16} {value}" + (f" ({flag.reason})" if flag.reason else ""))
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(prog="fingerprint", description=__doc__)
    show = parser.add_subparsers(dest="command", required=True).add_parser("show")
    show.add_argument("--date", type=date.fromisoformat, required=True)
    show.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        f = fingerprint(args.date)
    except (DayRefused, DayNotReady) as e:
        sys.exit(f"refused: {e}")
    print(f.model_dump_json(indent=2) if args.json else report(f))


if __name__ == "__main__":
    main()
