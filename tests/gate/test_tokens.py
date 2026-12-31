"""Run tokens, over the real HTTP path. FastMCP's in-memory test client skips token checks entirely,
so a test written with it would prove nothing."""

import asyncio
import base64
import json
from datetime import UTC, date, datetime, timedelta

import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agents import run_token
from gateway import server, token
from gateway.cutoff import DayRefused, as_of_for, utc_text
from ingest.timeutil import et_to_utc
from tests.gate.conftest import AS_OF, DAY, NEXT

pytestmark = pytest.mark.gate
KEY = Ed25519PrivateKey.generate()
PUBLIC = base64.b64encode(KEY.public_key().public_bytes_raw()).decode()

# Written out, not read from the code: a claim dropped there must fail here.
REQUIRED = ("iss", "aud", "sub", "jti", "iat", "exp", "as_of")


def claims(**change):
    now = datetime.now(UTC)
    out = {
        "iss": token.ISSUER, "aud": token.AUDIENCE, "sub": "run-1", "jti": "t1", "iat": now,
        "exp": now + timedelta(minutes=5), "as_of": utc_text(AS_OF),
    } | change  # fmt: skip
    return {k: v for k, v in out.items() if v is not None}


def sign(key=KEY, algorithm="EdDSA", **change):
    return jwt.encode(claims(**change), key, algorithm=algorithm)


def tampered():
    """A real token whose as_of was edited afterwards. The signature no longer fits."""
    head, _, signature = sign().split(".")
    body = json.dumps(claims(iat=1, exp=4e9, as_of="2030-01-02T19:30:00Z")).encode()
    return ".".join([head, base64.urlsafe_b64encode(body).decode().rstrip("="), signature])


BAD = {
    "missing": lambda: None,
    "garbage": lambda: "not-a-token",
    "forged with another key": lambda: sign(Ed25519PrivateKey.generate()),
    "edited after signing": tampered,
    "expired": lambda: sign(exp=datetime.now(UTC) - timedelta(seconds=1)),
    "unsigned": lambda: sign(None, "none"),
    "signed with the public key as a password": lambda: sign(PUBLIC, "HS256"),
    "another issuer": lambda: sign(iss="someone-else"),
    "for another service": lambda: sign(aud="something-else"),
    "as_of one minute late": lambda: sign(as_of=utc_text(AS_OF + timedelta(minutes=1))),
    "as_of without a time zone": lambda: sign(as_of="2025-08-06T18:30:00"),
    "as_of as a number": lambda: sign(as_of=1754505000),
    "a refused day": lambda: sign(as_of=utc_text(et_to_utc(date(2025, 12, 24), "14:30"))),
    "empty run id": lambda: sign(sub=""),
    **{f"no {c}": lambda c=c: sign(**{c: None}) for c in REQUIRED},
}


def ask(bearer: str | None, host: str = "gateway") -> httpx2.Response:
    """A plain tools/list request. The database is never reached, so none is needed here."""

    async def go():
        app = server.app(PUBLIC, "postgresql://nowhere.invalid/none", hosts=["gateway"])
        headers = {"accept": "application/json, text/event-stream", "host": host}
        if bearer is not None:
            headers["authorization"] = f"Bearer {bearer}"
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as c,
        ):
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            return await c.post("http://gateway/mcp", headers=headers, json=body)

    return asyncio.run(go())


def test_a_good_token_is_accepted():
    answer = ask(sign())
    assert answer.status_code == 200 and "get_prices" in answer.text


@pytest.mark.parametrize("name", BAD)
def test_a_bad_token_is_refused(name):
    answer = ask(BAD[name]())
    assert answer.status_code == 401
    assert "get_prices" not in answer.text


def test_an_unknown_host_is_refused():
    """Even with a good token: a web page must not reach the gateway under its own name."""
    assert ask(sign(), host="evil.example").status_code == 421


def test_the_issuer_takes_a_day_and_the_cutoff_is_always_1430():
    run = token.verify(run_token.issue("run-9", DAY, KEY), KEY.public_key())
    assert (run.run_id, run.as_of) == ("run-9", AS_OF)
    winter = token.verify(run_token.issue("r", date(2026, 1, 14), KEY), KEY.public_key())
    assert winter.as_of == datetime(2026, 1, 14, 19, 30, tzinfo=UTC)


@pytest.mark.parametrize("day", [date(2025, 12, 24), date(2026, 12, 24), date(2025, 12, 31)])
def test_no_token_for_a_day_that_may_settle_early(day):
    with pytest.raises(DayRefused, match=str(day)):
        run_token.issue("r", day, KEY)
    with pytest.raises(DayRefused):
        as_of_for(day)


def test_no_token_before_the_window_closes():
    with pytest.raises(ValueError, match="hasn't closed"):
        run_token.issue("r", DAY, KEY, now=AS_OF - timedelta(seconds=1))


@pytest.mark.db
def test_two_runs_at_once_never_see_each_others_day(world):
    world.conn.commit()

    async def go():
        async with world.client(world.token(DAY), world.token(NEXT)) as (a, b):
            calls = [c.call_tool("get_prices", {"days": 1}) for c in (a, b) * 5]
            return [r.structured_content["as_of"][:10] for r in await asyncio.gather(*calls)]

    assert asyncio.run(go()) == [str(DAY), str(NEXT)] * 5
