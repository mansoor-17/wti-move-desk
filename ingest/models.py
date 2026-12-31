"""Typed rows. The first of two locks on `available_at` (the second is the database schema).

Every row that can reach an agent carries `available_at` (UTC instant the public could first
see it) and `available_at_basis` (how we know). Neither has a default, so a loader that forgets
them fails here, before any SQL runs (CLAUDE.md hard rule 1).
"""

from __future__ import annotations

import datetime as dt
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ingest.timeutil import ensure_utc, start_of_day_et

# Keep in sync with the CHECK constraints in ingest/migrations/ (001-007).
Basis = Literal[
    "market_close_rule",  # price struck at a known market time (config/sources.yaml)
    "alfred_vintage_release_time",  # ALFRED first-vintage date + official release clock time
    "release_calendar_rule",  # scheduled release computed by rule (weekday + holiday shifts)
    "release_calendar_rule_unverified",  # same rule, for a period it was never checked against
    "release_calendar_override",  # verified exception from the agency's own notices
    "gdelt_first_seen",  # GDELT's batch stamp (docs/notes/gdelt-spike.md), never the page's time
    "nhc_issue_time",  # the later of a bulletin's printed time and its sent time
    "fomc_statement_time",  # printed on the Fed's own statement (config/calendars/fomc.yaml)
]
Source = Literal["fred", "alfred", "eia", "cftc", "gdelt", "nhc"]
FED = "FED_DECISION"  # series ID of the Fed's rate decisions
# News sources have exactly one honest basis each, and no other source may use it.
NEWS_BASIS = {"gdelt": "gdelt_first_seen", "nhc": "nhc_issue_time"}


class _Row(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PriceRow(_Row):
    series_id: str
    date: dt.date
    value: float
    market_time: datetime
    available_at: datetime
    available_at_basis: Literal["market_close_rule"]
    source: Literal["fred"] = "fred"

    @field_validator("market_time", "available_at")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)

    @model_validator(mode="after")
    def _not_before_market(self) -> PriceRow:
        if self.available_at < self.market_time:
            raise ValueError("a price can't be public before the market time it was struck")
        return self


class EvidenceRow(_Row):
    evidence_id: str
    source: Source
    series_id: str
    period_start: dt.date
    period_end: dt.date
    value: float | None
    unit: str | None = None
    available_at: datetime
    available_at_basis: Basis
    payload: dict[str, Any] = Field(default_factory=dict)
    title: str | None = None
    url: str | None = None

    @field_validator("available_at")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)

    @model_validator(mode="after")
    def _period_order(self) -> EvidenceRow:
        if self.period_end < self.period_start:
            raise ValueError("period_end before period_start")
        # Data about a period can't be public before that period's last day has begun (ET).
        if self.available_at < start_of_day_et(self.period_end):
            raise ValueError("available_at is before the period it describes ended")
        return self

    @model_validator(mode="after")
    def _fed_basis(self) -> EvidenceRow:
        # It puts a value before ALFRED's own date for it, so nothing else may borrow it.
        if (self.series_id == FED) != (self.available_at_basis == "fomc_statement_time"):
            raise ValueError(f"{self.series_id} rows can't use basis {self.available_at_basis}")
        return self

    @model_validator(mode="after")
    def _news_basis(self) -> EvidenceRow:
        used_by_news = self.available_at_basis in NEWS_BASIS.values()
        if (self.source in NEWS_BASIS or used_by_news) and (
            NEWS_BASIS.get(self.source) != self.available_at_basis
        ):
            raise ValueError(f"{self.source} rows can't use basis {self.available_at_basis}")
        return self


class CalendarEntry(_Row):
    """One release: `period` is the data's reference date (EIA week-ending, COT as-of date)."""

    source: Literal["eia_wpsr", "cftc_cot"]
    period: dt.date
    scheduled_at: datetime
    actual_at: datetime | None = None
    basis: Literal[
        "release_calendar_rule", "release_calendar_rule_unverified", "release_calendar_override"
    ]
    note: str | None = None

    @field_validator("scheduled_at", "actual_at")
    @classmethod
    def _utc(cls, v: datetime | None) -> datetime | None:
        return None if v is None else ensure_utc(v)

    @property
    def available_at(self) -> datetime:
        """The verified actual time when known; otherwise the scheduled time."""
        return self.actual_at or self.scheduled_at
