"""CFTC Commitments of Traders, disaggregated futures-only, WTI (DESIGN.md §3).

Publish-time rule: the data is a snapshot "as of" Tuesday and is published Friday 15:30 ET, after
the 14:30 window close, so it can only explain Monday onward. Holiday weeks, the 2025 shutdown
backlog and the twice-weekly schedule from Dec 2026 come from the release calendar
(ingest/calendar.py). A row whose release can't be determined is refused, never guessed.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from ingest import calendar, config
from ingest.models import EvidenceRow
from ingest.sources._http import get_json

URL = "https://publicreporting.cftc.gov/resource/{dataset}.json"
PAGE = 50_000
FIELDS = {
    "open_interest": "open_interest_all",
    "managed_money_long": "m_money_positions_long_all",
    "managed_money_short": "m_money_positions_short_all",
    "producer_long": "prod_merc_positions_long",
    "producer_short": "prod_merc_positions_short",
    "swap_long": "swap_positions_long_all",
    "swap_short": "swap__positions_short_all",  # sic: double underscore in CFTC's schema
}


def fetch(start: date, end: date) -> list[dict[str, Any]]:
    cfg = config.sources()["cftc_cot"]
    return get_json(
        URL.format(dataset=cfg["dataset"]),
        {
            "cftc_contract_market_code": cfg["contract_market_code"],
            "$where": f"report_date_as_yyyy_mm_dd between '{start}T00:00:00' and '{end}T00:00:00'",
            "$order": "report_date_as_yyyy_mm_dd",
            "$limit": PAGE,
        },
    )


def _num(x: Any) -> float | None:
    return None if x in (None, "") else float(x)


def parse(records: list[dict[str, Any]]) -> tuple[list[EvidenceRow], list[str]]:
    """Returns (rows, refused) where refused explains each record we couldn't time-stamp."""
    code = config.sources()["cftc_cot"]["contract_market_code"]
    rows, refused = [], []
    for rec in records:
        if rec.get("cftc_contract_market_code") != code:
            continue
        as_of = date.fromisoformat(rec["report_date_as_yyyy_mm_dd"][:10])
        try:
            release = calendar.entry("cftc_cot", as_of)
        except calendar.UntimeablePeriod as e:
            refused.append(f"{as_of}: {e}")
            continue
        fields = {k: _num(rec.get(v)) for k, v in FIELDS.items()}
        mm_long, mm_short = fields["managed_money_long"], fields["managed_money_short"]
        net = None if mm_long is None or mm_short is None else mm_long - mm_short
        rows.append(
            EvidenceRow(
                evidence_id=f"cftc:{code}:{as_of}",
                source="cftc",
                series_id=f"COT_DISAGG_FUT_{code}",
                period_start=as_of,
                period_end=as_of,
                value=net,
                unit="contracts (managed money net long)",
                available_at=release.available_at,
                available_at_basis=release.basis,
                payload={
                    **fields,
                    "market": rec.get("market_and_exchange_names"),
                    "release_note": release.note,
                },
                title=f"COT disaggregated futures-only, WTI, as of {as_of}",
                url="https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm",
            )
        )
    return rows, refused


def load(start: date, end: date) -> tuple[list[EvidenceRow], list[str]]:
    return parse(fetch(start, end))
