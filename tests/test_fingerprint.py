"""Fingerprint maths, on made-up prices that can be checked by hand.

The real 2026-03-05 check runs on the owner's machine (`fingerprint show --date 2026-03-05`),
because real prices stay out of git."""

import math
from datetime import UTC, date, datetime, timedelta

import pytest

from fingerprint import reader
from fingerprint.compute import NotEnoughPrices, compute
from gateway.cutoff import DayRefused
from ingest import config, db, missing
from tests.gate.conftest import AS_OF, DAY, SECOND, price, world  # noqa: F401  (a fixture)

CFG = config.load("fingerprint.yaml")
IDS = CFG["series"]
NOW = datetime(2025, 8, 6, 18, 30, tzinfo=UTC)
DAYS = [date(2025, 6, 2) + timedelta(days=i) for i in range(32)]
T = DAYS[-1]
# 20 changes of +1% and -1% in turn: mean 0, squares add up to 20, so the n-1 deviation is
# sqrt(20 / 19) = 1.025978...
USUAL = math.sqrt(20 / 19)


def path(last: float, step: float = 1.0) -> dict[date, float]:
    """Changes of +step and -step percent in turn, then `last` percent on day T."""
    values, v = {DAYS[0]: 100.0}, 100.0
    for i, d in enumerate(DAYS[1:]):
        v *= 1 + (last if d == T else step if i % 2 else -step) / 100
        values[d] = v
    return values


def world_of(**last):
    moves = {"wti": 0.0, "brent": 0.0, "gasoline": 0.0, "heating_oil": 0.0, "dollar": 0.0} | last
    return {IDS[k]: path(v) for k, v in moves.items()}


def go(prices, cfg=CFG):
    return compute(prices, T, NOW, cfg, quiet_z=1.0)


def flags(prices):
    return {k: f.value for k, f in go(prices).flags.items()}


def test_change_usual_size_and_z_by_hand():
    m = go(world_of(wti=-4.0)).moves["wti"]
    assert m.change == pytest.approx(-4.0)
    assert m.usual_size == pytest.approx(USUAL)
    assert m.z == pytest.approx(-4.0 / USUAL)
    assert m.changes_used == 20


def test_the_day_itself_does_not_count_as_usual():
    """A huge move must not make itself look normal."""
    small, huge = go(world_of(wti=1.0)), go(world_of(wti=50.0))
    assert small.moves["wti"].usual_size == pytest.approx(huge.moves["wti"].usual_size)


def test_later_prices_are_ignored():
    prices = world_of(wti=3.0)
    before = go(prices)
    for series in prices.values():
        series[T + timedelta(days=1)] = 1e9
    assert go(prices) == before


def test_gap_is_in_percentage_points():
    gap = go(world_of(wti=-4.0, brent=-1.5)).wti_minus_brent
    assert gap.change == pytest.approx(-2.5)


def test_big_and_quiet():
    assert flags(world_of(wti=-3.0))["big_move"] is True
    assert flags(world_of(wti=1.5))["big_move"] is False
    assert flags(world_of(wti=0.5))["quiet"] is True
    assert flags(world_of(wti=-1.5))["quiet"] is False


def uneven():
    """Brent's usual swings are half WTI's, so that the gap between them has a usual size."""
    return {**world_of(), IDS["brent"]: path(0.0, step=0.5)}


def test_who_led():
    p = uneven()
    p[IDS["wti"]], p[IDS["brent"]] = path(-4.0), path(-1.0, step=0.5)
    f = flags(p)
    assert (f["wti_led_brent"], f["brent_led_wti"]) == (True, False)
    # "As much as or more than WTI" (DESIGN.md §2.3): moving together counts as Brent's pattern.
    p[IDS["wti"]], p[IDS["brent"]] = path(4.0), path(4.1, step=0.5)
    f = flags(p)
    assert (f["wti_led_brent"], f["brent_led_wti"]) == (False, True)
    # Opposite directions, or a day when Brent hardly moved, are not Brent leading.
    p[IDS["wti"]], p[IDS["brent"]] = path(-1.0), path(4.0, step=0.5)
    assert flags(p)["brent_led_wti"] is False
    p[IDS["wti"]], p[IDS["brent"]] = path(0.1), path(0.2, step=0.5)
    assert flags(p)["brent_led_wti"] is False


def test_products_and_dollar():
    assert flags(world_of(wti=1.0, brent=1.0, gasoline=-3.0))["products_led"] is True
    assert flags(world_of(wti=4.0, brent=1.0, gasoline=-3.0))["products_led"] is False
    assert flags(world_of(dollar=1.5))["dollar_strong"] is True
    assert flags(world_of(dollar=-1.5))["dollar_strong"] is False


def test_risk_off_is_unknown_never_no():
    f = go(world_of(wti=-5.0))
    assert f.flags["risk_off"].value is None and "cutoff" in f.flags["risk_off"].reason
    assert set(f.not_used) == {"SP500", "VIXCLS", "OVXCLS"}


def test_a_blank_day_makes_the_number_and_its_flags_unknown():
    prices = world_of(wti=3.0, brent=3.0)
    del prices[IDS["brent"]][T]
    f = go(prices)
    assert f.moves["brent"].z is None and f.wti_minus_brent.z is None
    assert f.flags["brent_led_wti"].value is None and f.flags["products_led"].value is None
    assert f.flags["big_move"].value is True  # doesn't need Brent


def test_blanks_in_the_past_reach_further_back_but_not_forever():
    prices = world_of(brent=1.0)
    del prices[IDS["brent"]][DAYS[20]]  # one blank costs two changes
    m = go(prices).moves["brent"]
    assert m.changes_used == 20 and m.z is not None
    for d in DAYS[2:14]:
        prices[IDS["brent"]].pop(d, None)
    m = go(prices).moves["brent"]
    assert m.changes_used < 20 and m.z is None and "past changes" in m.reason


def test_too_little_history_is_refused():
    prices = world_of()
    prices[IDS["wti"]] = {d: 60.0 for d in DAYS[-21:]}
    with pytest.raises(NotEnoughPrices):
        go(prices)


def test_a_price_of_zero_or_below_gives_no_percentage():
    """WTI closed below zero in April 2020. From -37 up to 9 is a rise, not "-124%"."""
    prices = world_of()
    prices[IDS["wti"]][DAYS[-2]] = -37.0
    m = go(prices).moves["wti"]
    assert m.change is None and m.z is None and "no usable price" in m.reason


# --- with the database ----------------------------------------------------------------------


@pytest.mark.db
@pytest.mark.gate
def test_reader_gives_the_same_answer_with_later_rows_present(world):  # noqa: F811
    world.conn.commit()
    before = reader.fingerprint(DAY, world.url)
    assert before.moves["wti"].z is not None and before.as_of == AS_OF
    db.insert_prices(world.conn, [price("DCOILWTICO", DAY + timedelta(days=2), 1e9)])
    # Brent's price for the day itself, stamped a second late: now it is a hole, not a number.
    assert reader.fingerprint(DAY, world.url) == before
    world.conn.execute(
        "UPDATE prices SET available_at = %s WHERE series_id = 'DCOILBRENTEU' AND date = %s",
        (AS_OF + SECOND, DAY),
    )
    world.conn.commit()
    with pytest.raises(reader.DayNotReady, match="DCOILBRENTEU 2025-08-06"):
        reader.fingerprint(DAY, world.url)


@pytest.mark.db
@pytest.mark.parametrize("series", ["DCOILWTICO", "DGASNYH"])
def test_a_lost_price_stops_the_fingerprint(world, series):  # noqa: F811
    lost = date(2025, 7, 22)
    world.conn.execute("DELETE FROM prices WHERE series_id = %s AND date = %s", (series, lost))
    world.conn.commit()
    with pytest.raises(reader.DayNotReady, match=str(lost)):
        reader.fingerprint(DAY, world.url)


@pytest.mark.db
def test_a_day_fred_leaves_blank_is_not_a_hole(conn):
    blank = date(2025, 8, 25)  # listed for Brent in config/sources.yaml, but not for gasoline
    db.insert_prices(conn, [price("DCOILWTICO", blank, 60)])
    assert missing.series_holes(conn, "DCOILBRENTEU", blank, blank) == []
    assert missing.series_holes(conn, "DGASNYH", blank, blank) == [blank]


@pytest.mark.db
def test_refused_days_and_non_trading_days(world):  # noqa: F811
    world.conn.commit()
    with pytest.raises(DayRefused):
        reader.fingerprint(date(2025, 12, 24), world.url)
    with pytest.raises(reader.DayNotReady, match="not a trading day"):
        reader.fingerprint(date(2025, 8, 3), world.url)
