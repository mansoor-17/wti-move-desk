"""Checks the run token: a signed note saying which run this is and what moment it may see up to.

The orchestrator signs with a private key (agents/run_token.py). The gateway holds only the public
key, so it can check tokens but not make them. Two times that must not be mixed up:
  exp    real clock time: is this pass still valid?
  as_of  the past: what could be known back then?
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from datetime import datetime

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from gateway.cutoff import check_as_of

ISSUER = "wti-orchestrator"
AUDIENCE = "wti-evidence-gateway"
ALGORITHM = "EdDSA"  # fixed here, never read from the token
CLAIMS = ["iss", "aud", "sub", "jti", "iat", "exp", "as_of"]
_UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


class BadToken(ValueError):
    pass


@dataclass(frozen=True)
class Run:
    run_id: str
    token_id: str
    as_of: datetime


def public_key(text: str) -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(text, validate=True))


def verify(token: str, key: Ed25519PublicKey) -> Run:
    try:
        # `require` matters: without it a token that has no expiry at all would pass.
        c = jwt.decode(token, key, algorithms=[ALGORITHM], issuer=ISSUER, audience=AUDIENCE,
                       options={"require": CLAIMS})  # fmt: skip
        if not isinstance(c["as_of"], str) or not _UTC.fullmatch(c["as_of"]):
            raise BadToken("as_of is not a UTC time")
        as_of = datetime.fromisoformat(c["as_of"])
        check_as_of(as_of)
    except (jwt.PyJWTError, ValueError) as e:
        raise BadToken(type(e).__name__) from e
    if not c["sub"] or not c["jti"]:
        raise BadToken("empty run id or token id")
    return Run(run_id=c["sub"], token_id=c["jti"], as_of=as_of)
