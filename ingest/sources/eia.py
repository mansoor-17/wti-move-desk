"""EIA weekly petroleum stocks via API v2 (DESIGN.md §3).

Publish-time rule: the API returns only the week-ending Friday (`period`) and no release time,
so available_at comes from the EIA release calendar (ingest/calendar.py): Wednesday 10:30 ET,
Thursday 12:00 ET in holiday weeks, plus verified overrides (e.g. the delayed 2025-12-29 issue).

Caveat (ADR-004 material): the API serves current values. Weekly stocks are rarely revised, so
the stored value is very close to, but not guaranteed identical with, the first-printed one.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from ingest import calendar, config
from ingest.models import EvidenceRow
from ingest.sources._http import api_key, get_json

URL = "https://api.eia.gov/v2/seriesid/PET.{series}.W"
PAGE = 5000


def fetch(series_id: str, start: date, end: date) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    offset = 0
    while True:
        body = get_json(
            URL.format(series=series_id),
            {
                "api_key": api_key("EIA_API_KEY"),
                "start": start.isoformat(),
                "end": end.isoformat(),
                "offset": offset,
                "length": PAGE,
            },
        )
        resp = body.get("response", {})
        data = resp.get("data", [])
        out.extend(data)
        offset += len(data)
        if not data or offset >= int(resp.get("total", 0)):
            return out


def parse(series_id: str, data: list[dict[str, Any]]) -> list[EvidenceRow]:
    title = config.sources()["eia_weekly"][series_id]["title"]
    rows = []
    for item in data:
        if item.get("value") in (None, ""):
            continue
        week_ending = date.fromisoformat(item["period"])
        release = calendar.entry("eia_wpsr", week_ending)
        unit = item.get("units") or item.get("value-units") or item.get("unit")
        rows.append(
            EvidenceRow(
                evidence_id=f"eia:{series_id}:{week_ending}",
                source="eia",
                series_id=series_id,
                period_start=week_ending - timedelta(days=6),
                period_end=week_ending,
                value=float(item["value"]),
                unit=unit,
                available_at=release.available_at,
                available_at_basis=release.basis,
                payload={"release_note": release.note} if release.note else {},
                title=title,
                url=f"https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s={series_id}&f=W",
            )
        )
    return rows


def load(series_id: str, start: date, end: date) -> list[EvidenceRow]:
    # The seriesid route doesn't apply start/end reliably, so the range is enforced here too.
    lo, hi = start.isoformat(), end.isoformat()
    data = [d for d in fetch(series_id, start, end) if lo <= d["period"] <= hi]
    return parse(series_id, data)
