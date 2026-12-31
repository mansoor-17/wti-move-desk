"""The orchestrator's side of the run token: sign it. Only this module uses the private key.

Agents never see the token. It belongs in the HTTP client that code builds for them, and nowhere
else: not in prompts, graph state, logs or traces.
"""

from __future__ import annotations

import base64
import os
import uuid
from datetime import UTC, date, datetime, timedelta

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dotenv import load_dotenv

from gateway import token as run_token
from gateway.cutoff import as_of_for, utc_text

LIFETIME = timedelta(minutes=30)  # longer than any run should take


def private_key(text: str | None = None) -> Ed25519PrivateKey:
    if text is None:
        load_dotenv()
        text = os.environ.get("RUN_TOKEN_PRIVATE_KEY")
    if not text:
        raise RuntimeError("RUN_TOKEN_PRIVATE_KEY is not set (run `make gateway-setup`)")
    return Ed25519PrivateKey.from_private_bytes(base64.b64decode(text, validate=True))


def issue(
    run_id: str, day: date, key: Ed25519PrivateKey | None = None, now: datetime | None = None
) -> str:
    """A token for one run of `day`. Takes the day, not a time: the cutoff is always 14:30 ET.

    Check the day first with fingerprint.reader.check_day (is it a trading day, are prices whole).
    """
    now = now or datetime.now(UTC)
    as_of = as_of_for(day)
    if as_of > now:
        raise ValueError(f"{day}'s window hasn't closed yet")
    return jwt.encode(
        {
            "iss": run_token.ISSUER,
            "aud": run_token.AUDIENCE,
            "sub": run_id,
            "jti": uuid.uuid4().hex,
            "iat": now,
            "exp": now + LIFETIME,
            "as_of": utc_text(as_of),
        },
        key or private_key(),
        algorithm=run_token.ALGORITHM,
    )
