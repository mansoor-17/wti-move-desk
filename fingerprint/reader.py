"""Gets the fingerprint its prices, through the gateway's own locked login (gateway/db.py)."""

from __future__ import annotations

from datetime import date

from fingerprint.compute import Fingerprint, NotEnoughPrices, compute
from gateway.cutoff import as_of_for
from gateway.db import gated
from ingest import config, missing


class DayNotReady(ValueError):
    """Not a trading day, or a price is lost. A wrong window is worse than no answer."""


def check_day(conn, day: date) -> list[date]:
    """The WTI trading days the fingerprint needs, oldest first. Refuses if any price is lost."""
    cfg = config.load("fingerprint.yaml")
    days = [
        r[0]
        for r in conn.execute(
            "SELECT date FROM prices WHERE series_id = %s AND date <= %s"
            " ORDER BY date DESC LIMIT %s",
            (missing.WTI, day, cfg["max_lookback_days"] + 2),
        )
    ][::-1]
    if not days or days[-1] != day:
        raise DayNotReady(f"{day} is not a trading day, or its WTI price isn't loaded")
    lost = {missing.WTI: missing.wti_prices(conn, days[0], day)}
    for series in cfg["series"].values():
        lost.setdefault(series, missing.series_holes(conn, series, days[0], day))
    if lost := {s: d for s, d in lost.items() if d}:
        raise DayNotReady(
            "prices missing: " + "; ".join(f"{s} {', '.join(map(str, d))}" for s, d in lost.items())
        )
    return days


def fingerprint(day: date, url: str | None = None) -> Fingerprint:
    cfg = config.load("fingerprint.yaml")
    as_of = as_of_for(day)
    with gated(as_of, url) as conn:
        days = check_day(conn, day)
        prices: dict[str, dict[date, float]] = {}
        for series, d, value in conn.execute(
            "SELECT series_id, date, value FROM prices"
            " WHERE series_id = ANY(%s) AND date BETWEEN %s AND %s AND available_at <= %s",
            (list(cfg["series"].values()), days[0], day, as_of),
        ):
            prices.setdefault(series, {})[d] = value
    try:
        return compute(prices, day, as_of, cfg, config.load("pit.yaml")["quiet_day_z"])
    except NotEnoughPrices as e:
        raise DayNotReady(str(e)) from e
