"""The gate: for every tool, nothing published after 14:30 ET comes out. All data is made up."""

import asyncio
import json
from datetime import date, timedelta

import psycopg
import pytest

from gateway import db as gateway_db
from gateway import queries
from gateway.cutoff import UNVERIFIED, UNVERIFIED_MIN_AGE, visible
from ingest import calendar, db
from ingest.sources import eia, fomc
from ingest.timeutil import et_to_utc
from tests.gate.conftest import (
    AS_OF,
    CASES,
    DAY,
    NEXT,
    SECOND,
    ToolRefused,
    evidence,
    late,
    planted,
    price,
    storm,
)
from tests.test_stories import article, build

pytestmark = [pytest.mark.gate, pytest.mark.db]
TOOLS = sorted(CASES)
TIME_WORDS = ("as_of", "asof", "cutoff", "now", "available", "token", "until", "before", "date")


def run(coro):
    return asyncio.run(coro)


def text(answer) -> str:
    return json.dumps(answer)


def test_every_tool_has_a_leak_test(world):
    """A tool added without a canary above fails here. The list comes from the server itself."""

    async def listed():
        async with world.client(world.token()) as c:
            return (await c.list_tools(), await c.list_resources(), await c.list_prompts(),
                    await c.list_resource_templates())  # fmt: skip

    tools, *others = run(listed())
    assert {t.name for t in tools} == set(CASES)
    assert others == [[], [], []]  # other ways to hand out data would need tests too


@pytest.mark.parametrize("tool", TOOLS)
def test_a_row_at_the_cutoff_is_returned(world, tool):
    """Without this, the tests below could pass because the tool never looks at the canary."""
    case = CASES[tool]
    case.plant(world.conn, AS_OF)
    planted(world, case)
    assert case.marker in text(run(world.call(tool)))


@pytest.mark.parametrize("at", late(), ids=["one-second", "one-minute"])
@pytest.mark.parametrize("tool", TOOLS)
def test_a_later_row_is_invisible(world, tool, at):
    case = CASES[tool]
    case.plant(world.conn, at)
    planted(world, case)
    assert case.marker not in text(run(world.call(tool)))


@pytest.mark.parametrize("tool", TOOLS)
def test_later_rows_change_nothing_at_all(world, tool):
    """Averages, counts, "latest" marks and statuses carry no canary text. So: the whole answer must
    be the same with and without a pile of extreme later rows."""
    t = et_to_utc(DAY, "10:00")
    title = "Refinery outage cuts fuel output"
    db.insert_evidence(world.conn, [article(1, title, t), storm(1, t, "Storm One")])
    build(world.conn, DAY)
    before = run(world.call(tool))

    after = AS_OF + SECOND
    db.insert_evidence(world.conn, [
        article(2, title, after), article(3, "Refinery outage spreads", after),
        storm(2, after, "Storm Two"),
        evidence("eia", "WCESTUS1", date(2025, 8, 1), after, 9e9, "release_calendar_override"),
        evidence("cftc", "COT_DISAGG_FUT_067651", date(2025, 8, 5), after, 9e9,
                 "release_calendar_override"),
        evidence("alfred", "CPIAUCSL", date(2025, 7, 31), after, 9e9,
                 "alfred_vintage_release_time"),
    ])  # fmt: skip
    db.insert_prices(world.conn, [price("DCOILWTICO", NEXT + timedelta(days=1), 9e9)])
    world.conn.execute(
        "INSERT INTO refused_bulletins (source, utc_day, possible_from, reason, text, leaves_gap)"
        " VALUES ('nhc', %s, %s, 'unreadable', 'x', true)", (DAY, after),
    )  # fmt: skip
    build(world.conn, NEXT)
    assert run(world.call(tool)) == before


def test_a_story_never_shows_the_next_days_copies(world):
    """The 10:00 story is on time. Its next-day row, with one more copy, is not."""
    title = "Ministers agree surprise output deal"
    db.insert_evidence(world.conn, [
        article(1, title, et_to_utc(DAY, "10:00")), article(2, title, AS_OF + timedelta(minutes=1)),
    ])  # fmt: skip
    build(world.conn, DAY)
    build(world.conn, NEXT)
    world.conn.commit()
    (story,) = run(world.call("get_news_stories"))["items"]
    assert story["copies"] == 1
    # The database lock by itself: no filter in this query at all.
    counts = "SELECT as_of, articles FROM news_stories WHERE story_id = 'gdelt:000001'"
    with gateway_db.gated(AS_OF, world.url) as c:
        assert c.execute(counts).fetchall() == [(AS_OF, 1)]
    with gateway_db.gated(et_to_utc(NEXT, "14:30"), world.url) as c:
        assert c.execute(counts).fetchall() == [(et_to_utc(NEXT, "14:30"), 2)]


# --- each lock alone ------------------------------------------------------------------------

NO_FILTER = (
    "(%(as_of)s::timestamptz IS NOT NULL AND %(unverified)s::text IS NOT NULL"
    " AND %(old_enough)s::timestamptz IS NOT NULL)"
)
FILTERED = [t for t in TOOLS if t != "get_news_stories"]  # news: tested just above


@pytest.mark.parametrize("tool", FILTERED)
def test_postgres_alone_hides_the_canary(world, tool, monkeypatch):
    """Someone forgets the filter in a new tool."""
    monkeypatch.setattr(queries, "GATE", NO_FILTER)
    monkeypatch.setattr(queries, "recheck", lambda r: r)
    case = CASES[tool]
    case.plant(world.conn, AS_OF + SECOND)
    planted(world, case)
    assert case.marker not in text(run(world.call(tool)))


@pytest.mark.parametrize("tool", TOOLS)
def test_the_gateway_filter_alone_hides_the_canary(world, tool, monkeypatch):
    """Row security is off, as it would be for the tables' owner."""
    monkeypatch.setattr(gateway_db, "check_lock", lambda conn: None)
    world.url = world.admin_url
    case = CASES[tool]
    case.plant(world.conn, AS_OF + SECOND)
    planted(world, case)
    assert case.marker not in text(run(world.call(tool)))


@pytest.mark.parametrize("tool", FILTERED)
def test_with_both_locks_off_the_last_check_returns_nothing(world, tool, monkeypatch):
    """Also proves the tests above are real: with every lock off, the canary does come through."""
    monkeypatch.setattr(queries, "GATE", NO_FILTER)
    monkeypatch.setattr(gateway_db, "check_lock", lambda conn: None)
    world.url = world.admin_url
    case = CASES[tool]
    case.plant(world.conn, AS_OF + SECOND)
    planted(world, case)
    with pytest.raises(ToolRefused, match="Error calling tool") as e:
        run(world.call(tool))
    assert case.marker not in str(e.value)
    monkeypatch.setattr(queries, "recheck", lambda r: r)
    assert case.marker in text(run(world.call(tool)))


# --- the database login ---------------------------------------------------------------------


def test_no_cutoff_means_no_rows(world):
    world.conn.commit()
    with psycopg.connect(world.url, autocommit=True) as c:
        for _ in range(2):  # the second time, the setting is left over as an empty string
            for table in ("prices", "evidence", "source_loads", "news_builds"):
                assert c.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table
            with c.transaction():
                c.execute("SELECT set_config('gate.as_of', %s, true)", (AS_OF.isoformat(),))
                assert c.execute("SELECT count(*) FROM prices").fetchone()[0] > 0


def test_postgres_alone_hides_later_bookkeeping(world):
    """That a bulletin couldn't be read, or that a day was loaded, can also be news from later."""
    for at in (AS_OF, AS_OF + SECOND):
        world.conn.execute(
            "INSERT INTO refused_bulletins"
            " (source, utc_day, possible_from, reason, text, leaves_gap)"
            " VALUES ('nhc', %s, %s, 'unreadable', 'x', true)", (DAY, at),
        )  # fmt: skip
    # A refused correction whose original is served. Its very existence may be news from later.
    world.conn.execute(
        "INSERT INTO refused_bulletins"
        " (source, utc_day, possible_from, reason, text, leaves_gap)"
        " VALUES ('nhc', %s, %s, 'correction', 'y', false)", (DAY, AS_OF - SECOND),
    )  # fmt: skip
    world.conn.commit()
    with gateway_db.gated(AS_OF, world.url) as c:
        seen = c.execute("SELECT possible_from FROM refused_bulletins").fetchall()
        last = c.execute("SELECT max(utc_day) FROM source_loads").fetchone()
    assert (seen, last) == ([(AS_OF,)], (DAY,))


def test_the_login_cannot_write_or_see_unlisted_columns(world):
    world.conn.commit()
    with psycopg.connect(world.url, autocommit=True) as c:
        for query in (
            "SELECT url FROM evidence", "SELECT ingested_at FROM prices", "SELECT * FROM prices",
            "SELECT rows_kept FROM source_loads", "SELECT * FROM revisions_seen",
            "SELECT * FROM release_calendar", "SELECT * FROM news_story_articles",
            "SELECT reason FROM refused_bulletins", "DELETE FROM prices",
            "UPDATE evidence SET available_at = now()",
        ):  # fmt: skip
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(query)


def test_the_gateway_refuses_a_login_that_sees_everything(world):
    with pytest.raises(gateway_db.LockOff), gateway_db.gated(AS_OF, world.admin_url):
        pass


# --- release times nobody confirmed ---------------------------------------------------------


def test_unconfirmed_times_count_only_when_old(world, monkeypatch):
    edge = AS_OF - UNVERIFIED_MIN_AGE
    old, recent = edge - SECOND, edge
    assert visible(old, UNVERIFIED, AS_OF) and not visible(recent, UNVERIFIED, AS_OF)
    db.insert_evidence(world.conn, [
        evidence("cftc", "COT_DISAGG_FUT_067651", date(2025, 4, 29), old, 1, UNVERIFIED),
        evidence("cftc", "COT_DISAGG_FUT_067651", date(2025, 5, 6), recent, 2, UNVERIFIED),
    ])  # fmt: skip

    def dates():
        found = run(world.call("get_positioning", {"reports": 8}))["items"]
        return [i["as_of_date"] for i in found]

    assert dates() == ["2025-04-29"]
    monkeypatch.setattr(queries, "GATE", NO_FILTER)  # and Postgres draws the line at the same place
    monkeypatch.setattr(queries, "recheck", lambda r: r)
    assert dates() == ["2025-04-29"]


def test_a_withheld_report_is_announced(world, monkeypatch):
    real = calendar._unverified_case
    week = date(2025, 8, 1)
    db.insert_evidence(world.conn, eia.parse("WCESTUS1", [{"period": str(week), "value": "1"}]))
    monkeypatch.setattr(
        calendar, "_unverified_case", lambda s, p: (s, p) == ("eia_wpsr", week) or real(s, p)
    )
    db.restamp(world.conn)
    answer = run(world.call("get_inventories", {"series": ["WCESTUS1"]}))
    assert answer["status"][0]["status"] == "withheld"
    assert "2025-08-01" in answer["status"][0]["note"]
    assert "2025-08-01" not in [i["week_ending"] for i in answer["items"]]


# --- arguments ------------------------------------------------------------------------------


def _names(schema) -> set[str]:
    if isinstance(schema, list):
        return set().union(*map(_names, schema)) if schema else set()
    if not isinstance(schema, dict):
        return set()
    return set(schema.get("properties", {})).union(*map(_names, schema.values()))


def test_no_tool_has_a_time_argument(world):
    async def go():
        async with world.client(world.token()) as c:
            return await c.list_tools()

    for tool in run(go()):
        schema = tool.input_schema
        assert schema["additionalProperties"] is False, tool.name
        for name in _names(schema):
            assert not any(w in name.lower() for w in TIME_WORDS), f"{tool.name}: {name}"


@pytest.mark.parametrize("tool", TOOLS)
def test_a_later_cutoff_as_an_argument_is_refused(world, tool):
    case = CASES[tool]
    case.plant(world.conn, AS_OF + SECOND)
    planted(world, case)
    for name in ("as_of", "cutoff", "available_at", "token"):
        with pytest.raises(ToolRefused, match="Unexpected keyword argument") as e:
            run(world.call(tool, {name: "2030-01-01T00:00:00Z"}))
        assert case.marker not in str(e.value)


def test_a_crash_tells_the_agent_nothing(world, monkeypatch):
    def broken(conn, as_of, **_):
        raise RuntimeError("password=hunter2 row dated tomorrow")

    monkeypatch.setattr(queries, "macro", broken)
    with pytest.raises(ToolRefused, match="Error calling tool") as e:
        run(world.call("get_macro"))
    assert "hunter2" not in str(e.value) and "tomorrow" not in str(e.value)


# --- Fed decisions: the day of the statement, not the day the rate took effect ---------------


def fed(world, day):
    """What get_macro says about the Fed in a run for `day`."""
    answer = run(world.call("get_macro", {"series": ["FED_DECISION"]}, day=day))
    return [(i["period_end"], i["value"], i["change"]) for i in answer["items"]]


def decided(world, *days):
    rates = []
    known = calendar.fed_decisions()
    for last, d in zip(known, known[1:], strict=False):
        if d.day in days:
            for at, value in ((d.day, last.upper), (d.day + timedelta(days=1), d.upper)):
                rates.append({"date": str(at), "value": str(value), "realtime_start": str(at)})
    db.insert_evidence(world.conn, fomc.parse(rates, min(days), max(days))[0])


def test_a_fed_cut_belongs_to_the_day_it_was_announced(world):
    decided(world, date(2025, 7, 30), date(2025, 9, 17))
    july, september = ("2025-07-30", 4.5, 0), ("2025-09-17", 4.25, -0.25)
    assert fed(world, date(2025, 9, 16)) == [july]
    assert fed(world, date(2025, 9, 17)) == [july, september]
    assert fed(world, date(2025, 9, 18)) == [july, september]  # with the 17th's time, so not new


def test_a_sunday_decision_reaches_monday_not_friday(world):
    decided(world, date(2020, 3, 15))
    assert fed(world, date(2020, 3, 13)) == []
    assert [d for d, _, _ in fed(world, date(2020, 3, 16))] == ["2020-03-15"]


@pytest.mark.parametrize("lock", ["both", "postgres", "gateway"])
def test_a_later_fed_decision_is_hidden_by_each_lock_alone(world, monkeypatch, lock):
    decided(world, date(2025, 7, 30))
    late = "UPDATE evidence SET available_at = %s WHERE series_id = 'FED_DECISION'"
    world.conn.execute(late, (AS_OF,))
    if lock == "postgres":
        monkeypatch.setattr(queries, "GATE", NO_FILTER)
        monkeypatch.setattr(queries, "recheck", lambda r: r)
    if lock == "gateway":
        monkeypatch.setattr(gateway_db, "check_lock", lambda conn: None)
        world.url = world.admin_url
    assert len(fed(world, DAY)) == 1
    world.conn.execute(late, (AS_OF + SECOND,))
    assert fed(world, DAY) == []


def test_a_fed_decision_that_should_be_here_is_reported(world):
    decided(world, date(2025, 7, 30))
    answer = run(world.call("get_macro", {"series": ["FED_DECISION"]}, day=date(2025, 9, 17)))
    (status,) = answer["status"]
    assert status["status"] == "not_loaded" and "2025-09-17" in status["note"]
    assert "not proof of a surprise" in answer["notes"][-1]


def test_an_old_hole_among_the_returned_decisions_is_reported(world):
    """Twelve decisions reach back a year and a half, further than the usual check."""
    listed = [d.day for d in calendar.fed_decisions() if date(2024, 1, 1) < d.day <= DAY]
    decided(world, *(d for d in listed if d != date(2024, 6, 12)))
    ask = {"series": ["FED_DECISION"], "periods": 12}
    (status,) = run(world.call("get_macro", ask))["status"]
    assert status["status"] == "not_loaded" and "2024-06-12" in status["note"]
