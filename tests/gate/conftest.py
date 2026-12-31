"""A small made-up world, and a real gateway login that sees only this test's schema.

The danger here is a test that proves nothing: a gateway that quietly connected to the real tables
would never find the canary and every leak test would pass. So the login is pinned to the throwaway
schema, and each leak test first shows that the tool does return the row when it is on time.
"""

import base64
import os
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import httpx2
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from psycopg import sql
from psycopg.conninfo import make_conninfo

from agents import run_token
from gateway import server
from ingest import db
from ingest.models import EvidenceRow, PriceRow
from ingest.sources import eia, nhc
from ingest.timeutil import et_to_utc
from tests.test_stories import article, build, prepare

DAY = date(2025, 8, 6)  # a Wednesday; 14:30 ET = 18:30 UTC
NEXT = DAY + timedelta(days=1)
AS_OF = et_to_utc(DAY, "14:30")
SECOND = timedelta(seconds=1)
CANARY = "CANARY-LEAK-7F3A"
CANARY_NUMBER = 98765.4321
SERIES = {"DCOILWTICO": "14:30", "DCOILBRENTEU": "14:30", "DGASNYH": "14:30", "DHOILNYH": "14:30",
          "DTWEXBGS": "12:00", "SP500": "16:00", "VIXCLS": "16:15", "OVXCLS": "16:15"}  # fmt: skip


def price(series, day, value, at=None):
    at = at or et_to_utc(day, SERIES[series])
    return PriceRow(series_id=series, date=day, value=value, market_time=at, available_at=at,
                    available_at_basis="market_close_rule")  # fmt: skip


def evidence(source, series, period, at, value, basis, **more):
    return EvidenceRow(
        evidence_id=f"{source}:{series}:{period}", source=source, series_id=series,
        period_start=period, period_end=period, value=value, available_at=at,
        available_at_basis=basis, **more,
    )  # fmt: skip


def storm(n, at, title, text="calm"):
    day = at.astimezone(et_to_utc(DAY, "12:00").tzinfo).date()
    return EvidenceRow(
        evidence_id=f"nhc:AL992025:{n}", source="nhc", series_id="AL992025", period_start=day,
        period_end=day, value=60, unit="mph", available_at=at, available_at_basis="nhc_issue_time",
        title=title, payload={"advisory": str(n), "correction": None, "headlines": [],
                              "sent_time": at.isoformat(), "text": text},
    )  # fmt: skip


class ToolRefused(Exception):
    """What the agent is told when a call fails."""


@dataclass
class World:
    conn: psycopg.Connection  # the test's own login, which sees everything
    url: str  # the gateway's login, which must not
    admin_url: str
    key: Ed25519PrivateKey

    def app(self):
        public = base64.b64encode(self.key.public_key().public_bytes_raw()).decode()
        return server.app(public, self.url, hosts=["gateway"])

    def token(self, day=DAY, key=None, **more):
        return run_token.issue("run-1", day, key or self.key, **more)

    @asynccontextmanager
    async def client(self, *tokens):
        """Real HTTP requests to the real app, without opening a port."""
        app = self.app()

        def http(**kw):
            kw.pop("transport", None)
            return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), **kw)

        async with app.router.lifespan_context(app):
            clients = [
                Client(StreamableHttpTransport(
                    "http://gateway/mcp", auth=t, httpx_client_factory=http))
                for t in tokens
            ]  # fmt: skip
            opened = []
            try:
                for c in clients:
                    opened.append(await c.__aenter__())
                yield opened[0] if len(opened) == 1 else opened
            finally:
                for c in clients[: len(opened)]:
                    await c.__aexit__(None, None, None)

    async def call(self, tool: str, args: dict[str, Any] | None = None, day=DAY) -> dict:
        self.conn.commit()  # the gateway's own connection only sees committed rows
        async with self.client(self.token(day)) as c:
            answer = await c.call_tool(tool, args or {}, raise_on_error=False)
        # Raised out here: inside, the client wraps it in a group of other errors.
        if answer.is_error:
            raise ToolRefused(answer.content[0].text)
        return answer.structured_content


@pytest.fixture
def world(conn):
    prepare(conn, NEXT)
    start = NEXT - timedelta(days=70)
    days = [start + timedelta(days=i) for i in range(71)]
    db.insert_prices(conn, [
        price(s, d, 60 + (i % 7) * 0.5 + k)
        for k, s in enumerate(SERIES)
        for i, d in enumerate(days)
        if d.weekday() < 5 and d not in (date(2025, 6, 19), date(2025, 7, 4))
    ])  # fmt: skip
    for d in days[-14:]:
        db.replace_news_day(conn, "nhc", d, [], filter_version=nhc.LOAD_RULE)
    # A year of weeks for the "is anything missing" check, and the same week in earlier years.
    fridays = [date(2020, 7, 3) + timedelta(days=7 * i) for i in range(265)]  # to 2025-07-25
    weeks = [w for w in fridays if w >= date(2024, 7, 26) or w.month in (7, 8)]
    for s in ("WCESTUS1", "WPULEUS3"):
        db.insert_evidence(conn, eia.parse(s, [
            {"period": str(w), "value": str(1000 + i % 5)} for i, w in enumerate(weeks)
        ]))  # fmt: skip

    name, password = f"test_gateway_{uuid.uuid4().hex[:12]}", uuid.uuid4().hex
    schema = conn.execute("SELECT current_schema()").fetchone()[0]
    assert schema.startswith("test_")
    login = sql.Identifier(name)
    conn.execute(
        sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE wti_gateway").format(login, password)
    )
    conn.commit()
    here = {"options": f"-csearch_path={schema}"}
    admin = os.environ["DATABASE_URL"]
    try:
        yield World(
            conn, make_conninfo(admin, user=name, password=password, **here),
            make_conninfo(admin, **here), Ed25519PrivateKey.generate(),
        )  # fmt: skip
    finally:
        conn.rollback()
        conn.execute(sql.SQL("DROP ROLE {}").format(login))
        conn.commit()


# --- one canary per tool --------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    plant: Any  # (conn, time it became public) -> None
    exists: str  # SQL that finds the planted row
    marker: str = CANARY


def plant_price(conn, at):
    conn.execute("DELETE FROM prices WHERE series_id = 'DCOILBRENTEU' AND date = %s", (DAY,))
    db.insert_prices(conn, [price("DCOILBRENTEU", DAY, CANARY_NUMBER, at)])


def plant_eia(conn, at):
    week = date(2025, 8, 1)
    db.insert_evidence(conn, [
        evidence("eia", "WCESTUS1", week, at, 1, "release_calendar_override", title=CANARY)
    ])  # fmt: skip


def plant_cot(conn, at):
    db.insert_evidence(conn, [
        evidence("cftc", "COT_DISAGG_FUT_067651", date(2025, 8, 5), at, CANARY_NUMBER,
                 "release_calendar_override")
    ])  # fmt: skip


def plant_macro(conn, at):
    db.insert_evidence(conn, [
        evidence("alfred", "CPIAUCSL", date(2025, 7, 31), at, 1, "alfred_vintage_release_time",
                 title=CANARY)
    ])  # fmt: skip


def plant_news(conn, at):
    db.insert_evidence(conn, [article(1, f"{CANARY} pipeline halted by flood", at)])
    build(conn, DAY)
    build(conn, NEXT)  # a build that does contain a late canary


def plant_storm(conn, at):
    db.insert_evidence(conn, [storm(1, at, CANARY, text=CANARY)])


IN_EVIDENCE = "SELECT count(*) FROM evidence WHERE title LIKE '%CANARY%'"
CASES = {
    "get_prices": Case(plant_price, f"SELECT count(*) FROM prices WHERE value = {CANARY_NUMBER}",
                       str(CANARY_NUMBER)),
    "get_inventories": Case(plant_eia, IN_EVIDENCE),
    "get_positioning": Case(
        plant_cot, f"SELECT count(*) FROM evidence WHERE value = {CANARY_NUMBER}",
        str(CANARY_NUMBER)),
    "get_macro": Case(plant_macro, IN_EVIDENCE),
    "get_news_stories": Case(plant_news, IN_EVIDENCE),
    "get_storm_bulletins": Case(plant_storm, IN_EVIDENCE),
}  # fmt: skip


def planted(world, case) -> None:
    world.conn.commit()
    assert world.conn.execute(case.exists).fetchone()[0] == 1, "the canary was never stored"


def late(at: datetime = AS_OF) -> list[datetime]:
    return [at + SECOND, at + timedelta(minutes=1)]
