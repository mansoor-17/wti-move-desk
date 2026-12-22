"""FRED daily prices (DESIGN.md §2.2).

Publish-time rule: a price is public when the market struck it, not when FRED posted it ~2 days
later (traders saw it live). available_at = market_time = that date's close time in New York
(config/sources.yaml), converted to UTC.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from ingest import config
from ingest.models import PriceRow
from ingest.sources._http import api_key, get_json
from ingest.timeutil import et_to_utc

URL = "https://api.stlouisfed.org/fred/series/observations"


def fetch(series_id: str, start: date, end: date) -> dict[str, Any]:
    return get_json(
        URL,
        {
            "series_id": series_id,
            "api_key": api_key("FRED_API_KEY"),
            "file_type": "json",
            "observation_start": start.isoformat(),
            "observation_end": end.isoformat(),
        },
    )


def parse(series_id: str, payload: dict[str, Any]) -> list[PriceRow]:
    close = config.sources()["fred_prices"][series_id]["close_et"]
    rows = []
    for obs in payload.get("observations", []):
        if obs["value"] in (".", ""):  # FRED marks no-trade days (holidays) with "."
            continue
        d = date.fromisoformat(obs["date"])
        t = et_to_utc(d, close)
        rows.append(
            PriceRow(
                series_id=series_id,
                date=d,
                value=float(obs["value"]),
                market_time=t,
                available_at=t,
                available_at_basis="market_close_rule",
            )
        )
    return rows


def load(series_id: str, start: date, end: date) -> list[PriceRow]:
    return parse(series_id, fetch(series_id, start, end))
