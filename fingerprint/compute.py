"""How unusual was the day, and which prices moved with oil? Plain code, no LLM (DESIGN.md §2.3).

Every change runs between two consecutive WTI trading days, so all numbers cover the same window.
"Usual size" comes from days before T only; T itself never counts towards what is usual.

A number or flag that can't be worked out is None with a reason. None is not False: "we can't tell
whether investors fled risk" must never read as "they didn't".
"""

from __future__ import annotations

import statistics
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict

Series = dict[date, float]


class _Out(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Move(_Out):
    """`change` is in percent for a price, in percentage points for a gap."""

    series_id: str
    change: float | None = None
    usual_size: float | None = None
    z: float | None = None
    changes_used: int = 0
    reason: str | None = None


class Flag(_Out):
    value: bool | None
    reason: str | None = None


class Fingerprint(_Out):
    day: date
    previous_day: date
    as_of: datetime
    moves: dict[str, Move]
    wti_minus_brent: Move
    flags: dict[str, Flag]
    not_used: dict[str, str]


class NotEnoughPrices(ValueError):
    pass


def _changes(values: Series, days: list[date]) -> list[float | None]:
    """Percent change into each day after the first. None when either end has no value, or one of
    zero or below, as WTI had in April 2020: a percentage of that means nothing."""

    def change(a: date, b: date) -> float | None:
        before, after = values.get(a, 0), values.get(b, 0)
        return (after / before - 1) * 100 if before > 0 and after > 0 else None

    return [change(a, b) for a, b in zip(days, days[1:], strict=False)]


def _move(series_id: str, changes: list[float | None], cfg: dict) -> Move:
    *past, today = changes
    known = [c for c in past[-cfg["max_lookback_days"] :] if c is not None]
    used = known[-cfg["lookback_changes"] :]
    if today is None:
        return Move(series_id=series_id, reason="no usable price today or the trading day before")
    if len(used) < cfg["lookback_changes"]:
        return Move(series_id=series_id, change=today, changes_used=len(used),
                    reason=f"only {len(used)} past changes known")  # fmt: skip
    size = statistics.stdev(used)  # n-1, the usual choice for a sample
    if size == 0:
        return Move(series_id=series_id, change=today, usual_size=0.0, changes_used=len(used),
                    reason="the price never moved in the lookback")  # fmt: skip
    return Move(series_id=series_id, change=today, usual_size=size, z=today / size,
                changes_used=len(used))  # fmt: skip


def _flags(m: dict[str, Move], gap: Move, cfg: dict, quiet_z: float) -> dict[str, Flag]:
    near, big = cfg["noticeable_z"], cfg["big_z"]
    wti, brent, gasoline, heating, dollar = (
        m[k] for k in ("wti", "brent", "gasoline", "heating_oil", "dollar")
    )

    def flag(needs: list[Move], rule) -> Flag:
        for x in needs:
            if x.z is None:
                return Flag(value=None, reason=f"{x.series_id}: {x.reason}")
        return Flag(value=bool(rule()))

    return {
        "big_move": flag([wti], lambda: abs(wti.z) > big),
        "quiet": flag([wti], lambda: abs(wti.z) < quiet_z),
        # "WTI fell much more than Brent": the gap itself must be unusual.
        "wti_led_brent": flag(
            [wti, brent, gap], lambda: abs(gap.z) > near and abs(wti.change) > abs(brent.change)
        ),
        # "Brent moved as much as or more than WTI", on a day when Brent moved noticeably.
        "brent_led_wti": flag(
            [wti, brent],
            lambda: (
                abs(brent.z) > near
                and brent.change * wti.change > 0
                and abs(brent.change) >= abs(wti.change)
            ),
        ),
        "products_led": flag(
            [wti, brent, gasoline, heating],
            lambda: max(abs(gasoline.z), abs(heating.z)) > max(near, abs(wti.z), abs(brent.z)),
        ),
        "dollar_strong": flag([dollar], lambda: dollar.z > near),
        "risk_off": Flag(
            value=None, reason="needs stock and VIX closes, which come after the 14:30 ET cutoff"
        ),
    }


def compute(
    prices: dict[str, Series], day: date, as_of: datetime, cfg: dict, quiet_z: float
) -> Fingerprint:
    """`prices`: series id -> {date: value}. Values dated after `day` are ignored."""
    ids = cfg["series"]
    days = sorted(d for d in prices.get(ids["wti"], {}) if d <= day)
    if not days or days[-1] != day:
        raise NotEnoughPrices(f"no WTI price for {day}")
    days = days[-(cfg["max_lookback_days"] + 2) :]  # N past changes + today's need N+2 prices
    if len(days) < cfg["lookback_changes"] + 2:
        raise NotEnoughPrices(f"only {len(days)} WTI trading days up to {day}")

    changes = {name: _changes(prices.get(sid, {}), days) for name, sid in ids.items()}
    moves = {name: _move(ids[name], c, cfg) for name, c in changes.items()}
    gaps = [
        None if w is None or b is None else w - b
        for w, b in zip(changes["wti"], changes["brent"], strict=True)
    ]
    gap = _move("wti_minus_brent", gaps, cfg)
    return Fingerprint(
        day=day,
        previous_day=days[-2],
        as_of=as_of,
        moves=moves,
        wti_minus_brent=gap,
        flags=_flags(moves, gap, cfg, quiet_z),
        not_used={s: "closes after the 14:30 ET cutoff" for s in cfg["closes_after_cutoff"]},
    )
