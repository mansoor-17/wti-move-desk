"""ALFRED macro first releases (DESIGN.md §3, CLAUDE.md hard rule 4).

Publish-time rule: ALFRED keeps every vintage of every observation, each with `realtime_start`
(the date that version of the number first existed). The first-release value of an observation
is the non-missing vintage with the earliest realtime_start; it became public on that date at the
release's official clock time (BLS 08:30 ET, FOMC 14:00 ET).

We request every vintage (output_type=1 over the whole real-time axis) and pick the first one here
in code, so the rule is visible and tested. Today's revised value is never used. Because the
date comes from ALFRED's own vintages, not a static schedule, releases the 2025 shutdown pushed late
(September jobs report on 2025-11-20) get their real date automatically.
"""

from __future__ import annotations

import calendar as cal
from datetime import date, timedelta
from typing import Any

from ingest import config
from ingest.models import EvidenceRow
from ingest.sources._http import api_key, get_json
from ingest.timeutil import et_to_utc, start_of_day_et

URL = "https://api.stlouisfed.org/fred/series/observations"
PAGE = 100_000
RT_CHUNK_DAYS = 1500  # < 2000 vintage dates per request, even for a daily series
RT_LEAD_DAYS = 60


def _fetch_period(series_id: str, start: date, end: date, rt_start: str, rt_end: str):
    out: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = get_json(
            URL,
            {
                "series_id": series_id,
                "api_key": api_key("FRED_API_KEY"),
                "file_type": "json",
                "observation_start": start.isoformat(),
                "observation_end": end.isoformat(),
                "realtime_start": rt_start,
                "realtime_end": rt_end,
                "output_type": 1,
                "limit": PAGE,
                "offset": offset,
            },
        )
        obs = page.get("observations", [])
        out.extend(obs)
        offset += len(obs)
        if not obs or offset >= int(page.get("count", 0)):
            return out


def fetch(series_id: str, start: date, end: date) -> list[dict[str, Any]]:
    """All vintages of observations in [start, end].

    ALFRED allows at most 2000 vintage dates per request; a daily series (DFEDTARU) has more, so
    the real-time axis is walked in chunks. A row whose real-time period crosses a chunk boundary
    comes back once per chunk (clipped), and first_releases() keeps the earliest, so chunking
    never makes a value look older than it is. The first chunk starts well before `start`, so
    no observation in range can have a vintage before it.
    """
    out: list[dict[str, Any]] = []
    rt = start - timedelta(days=RT_LEAD_DAYS)
    while True:
        rt_end = rt + timedelta(days=RT_CHUNK_DAYS - 1)
        if rt_end >= date.today() - timedelta(days=2):
            # Last chunk: ALFRED's open-ended marker (FRED's "today" can lag ours by a day).
            out.extend(_fetch_period(series_id, start, end, rt.isoformat(), "9999-12-31"))
            return out
        out.extend(_fetch_period(series_id, start, end, rt.isoformat(), rt_end.isoformat()))
        rt = rt_end + timedelta(days=1)


def period_of(obs_date: date, frequency: str) -> tuple[date, date]:
    if frequency == "monthly":
        return obs_date, obs_date.replace(day=cal.monthrange(obs_date.year, obs_date.month)[1])
    if frequency == "weekly_sat":  # FRED dates weekly claims by the week-ending Saturday
        return obs_date - timedelta(days=6), obs_date
    if frequency == "daily":
        return obs_date, obs_date
    raise ValueError(f"unknown frequency {frequency}")


def first_releases(observations: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per observation date, the earliest vintage that carries a real value."""
    first: dict[str, dict[str, Any]] = {}
    values: dict[str, set[str]] = {}
    for o in observations:
        if o["value"] in (".", ""):
            continue
        values.setdefault(o["date"], set()).add(o["value"])
        cur = first.get(o["date"])
        if cur is None or o["realtime_start"] < cur["realtime_start"]:
            first[o["date"]] = dict(o)
    for d, o in first.items():
        o["_values_seen"] = len(values[d])
    return first


def parse(series_id: str, observations: list[dict[str, Any]]) -> list[EvidenceRow]:
    cfg = config.sources()["alfred_macro"][series_id]
    rows = []
    for d, o in sorted(first_releases(observations).items()):
        obs_date = date.fromisoformat(d)
        p_start, p_end = period_of(obs_date, cfg["frequency"])
        released = date.fromisoformat(o["realtime_start"])
        available = et_to_utc(released, cfg["release_et"])
        # Safe side: a vintage dated before its own period ended (a rate effective tomorrow,
        # announced today) is clamped forward to the period's last day. Later, never earlier.
        available = max(available, start_of_day_et(p_end))
        rows.append(
            EvidenceRow(
                evidence_id=f"alfred:{series_id}:{d}",
                source="alfred",
                series_id=series_id,
                period_start=p_start,
                period_end=p_end,
                value=float(o["value"]),
                available_at=available,
                available_at_basis="alfred_vintage_release_time",
                payload={
                    "first_release": True,
                    "realtime_start": o["realtime_start"],
                    "distinct_values_seen": o["_values_seen"],
                },
                title=cfg["title"],
                url=f"https://alfred.stlouisfed.org/series?seid={series_id}",
            )
        )
    return rows


def load(series_id: str, start: date, end: date) -> list[EvidenceRow]:
    return parse(series_id, fetch(series_id, start, end))
