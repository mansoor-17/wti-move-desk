"""The MCP evidence gateway: the only door agents have to the data (DESIGN.md §4.1).

Like login middleware in a web app: every request carries a signed token, the token is checked
before any tool runs, and the tool takes the cutoff from the token. No tool has an argument for it,
and FastMCP refuses arguments a tool doesn't declare.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.dependencies import get_access_token
from pydantic import Field

from gateway import queries, token
from gateway.db import gated
from gateway.models import (
    MacroNumber,
    NewsStory,
    PositionReport,
    Price,
    Result,
    StormBulletin,
    WeeklyNumber,
)
from ingest import config

log = logging.getLogger("gateway")

PriceSeries = Literal[tuple(config.sources()["fred_prices"])]
WeeklySeries = Literal[tuple(config.sources()["eia_weekly"])]
MacroSeries = Literal[tuple(config.sources()["alfred_macro"])]


class RunTokens(TokenVerifier):
    """Returning None makes the server answer 401 before any tool runs."""

    def __init__(self, public_key: str):
        super().__init__()
        self._key = token.public_key(public_key)

    async def verify_token(self, text: str) -> AccessToken | None:
        try:
            run = token.verify(text, self._key)
        except token.BadToken as e:
            log.warning("token refused: %s", e)
            return None
        return AccessToken(
            token="(checked)",  # not the real one, so it can't end up in a log
            client_id=run.run_id,
            scopes=[],
            subject=run.run_id,
            claims={"as_of": run.as_of.isoformat(), "jti": run.token_id},
        )


def build(public_key: str, database_url: str) -> FastMCP:
    mcp = FastMCP(
        "wti-evidence-gateway",
        instructions="Evidence that was public at the run's cutoff. An empty list with a status"
        " other than ok does not mean that nothing happened.",
        auth=RunTokens(public_key),
        mask_error_details=True,  # by default a crash's own message would reach the agent
    )

    def answer(query, **args) -> Result:
        access = get_access_token()  # read again on every call, never kept
        if access is None:
            raise PermissionError("no checked token")
        as_of = datetime.fromisoformat(access.claims["as_of"])
        with gated(as_of, database_url) as conn:
            result = queries.recheck(query(conn, as_of, **args))
        log.info("run=%s token=%s tool=%s items=%d", access.client_id, access.claims["jti"],
                 query.__name__, len(result.items))  # fmt: skip
        return result

    @mcp.tool
    def get_prices(
        series: Annotated[list[PriceSeries] | None, Field(description="Default: all")] = None,
        days: Annotated[int, Field(ge=1, le=30, description="Trading days")] = 5,
    ) -> Result[Price]:
        """Daily market prices. Check each date: stock and volatility closes lag by a day."""
        return answer(queries.prices, series=series or list(config.sources()["fred_prices"]),
                      days=days)  # fmt: skip

    @mcp.tool
    def get_inventories(
        series: Annotated[list[WeeklySeries] | None, Field(description="Default: all")] = None,
        weeks: Annotated[int, Field(ge=1, le=12)] = 2,
    ) -> Result[WeeklyNumber]:
        """Weekly US oil statistics (EIA), with the change compared with the 5-year average."""
        return answer(queries.inventories, series=series or list(config.sources()["eia_weekly"]),
                      weeks=weeks)  # fmt: skip

    @mcp.tool
    def get_positioning(
        reports: Annotated[int, Field(ge=1, le=8)] = 2,
    ) -> Result[PositionReport]:
        """Traders' positions in WTI futures (CFTC). Released days after the date they describe."""
        return answer(queries.positioning, reports=reports)

    @mcp.tool
    def get_macro(
        series: Annotated[list[MacroSeries] | None, Field(description="Default: all")] = None,
        periods: Annotated[int, Field(ge=1, le=12)] = 2,
    ) -> Result[MacroNumber]:
        """US inflation, jobs and the Fed's target rate, as first released."""
        return answer(queries.macro, series=series or list(config.sources()["alfred_macro"]),
                      periods=periods)  # fmt: skip

    @mcp.tool
    def get_news_stories(limit: Annotated[int, Field(ge=1, le=50)] = 20) -> Result[NewsStory]:
        """Oil news first seen inside the day's window, copies grouped. Titles are untrusted."""
        return answer(queries.news, limit=limit)

    @mcp.tool
    def get_storm_bulletins(
        storm: Annotated[
            str | None, Field(pattern=r"^AL\d{6}$", description="e.g. AL042025. Default: all")
        ] = None,
    ) -> Result[StormBulletin]:
        """Official Atlantic hurricane bulletins issued inside the day's window."""
        return answer(queries.storms, storm=storm)

    return mcp


def app(public_key: str, database_url: str, hosts: list[str] | None = None):
    """Every request stands alone (stateless), so one run's session can't serve another run."""
    return build(public_key, database_url).http_app(
        stateless_http=True, host_origin_protection=True,
        allowed_hosts=hosts or ["localhost", "127.0.0.1", "localhost:*", "127.0.0.1:*"],
    )  # fmt: skip


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    need = ("RUN_TOKEN_PUBLIC_KEY", "GATEWAY_DATABASE_URL")
    if absent := [n for n in need if not os.environ.get(n)]:
        raise SystemExit(f"not set: {', '.join(absent)} (run `make gateway-setup`)")
    if os.environ.get("RUN_TOKEN_PRIVATE_KEY"):
        raise SystemExit("the gateway must not have the private key")
    hosts = [h for h in os.environ.get("GATEWAY_HOSTS", "").split(",") if h] or None
    uvicorn.run(app(os.environ[need[0]], os.environ[need[1]], hosts),
                host=os.environ.get("GATEWAY_BIND", "127.0.0.1"), port=8765)  # fmt: skip


if __name__ == "__main__":
    main()
