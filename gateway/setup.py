"""`make gateway-setup`: makes the run-token keys and the gateway's database password, once.

Writes them to .env (git-ignored) and prints none of them. Values already there are kept. Needs the
database running and migrated.
"""

from __future__ import annotations

import base64
import os
import re
import secrets
from pathlib import Path

import psycopg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

ENV = Path(__file__).resolve().parent.parent / ".env"
ROLE = "wti_gateway"


def _read(text: str) -> dict[str, str]:
    pairs = re.findall(r"(?m)^([A-Z_]+)=(.*)$", text)
    return {k: v.strip().strip("'\"") for k, v in pairs}


def _write(text: str, new: dict[str, str]) -> str:
    """Fill in an empty line for the key, or add one. Every other line stays as it is."""
    for key, value in new.items():
        text, n = re.subn(rf"(?m)^{key}=[ \t]*$", lambda _, k=key, v=value: f"{k}={v}", text)
        if not n:
            text = text.rstrip("\n") + f"\n{key}={value}\n"
    return text


def new_values(have: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    private = have.get("RUN_TOKEN_PRIVATE_KEY")
    if not private:
        private = base64.b64encode(Ed25519PrivateKey.generate().private_bytes_raw()).decode()
        out["RUN_TOKEN_PRIVATE_KEY"] = private
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private, validate=True))
    public = base64.b64encode(key.public_key().public_bytes_raw()).decode()
    if have.get("RUN_TOKEN_PUBLIC_KEY") not in (None, "", public):
        raise SystemExit("the two run-token keys in .env don't belong together; clear both")
    if not have.get("RUN_TOKEN_PUBLIC_KEY"):
        out["RUN_TOKEN_PUBLIC_KEY"] = public
    password = have.get("GATEWAY_DB_PASSWORD") or secrets.token_hex(24)
    if not have.get("GATEWAY_DB_PASSWORD"):
        out["GATEWAY_DB_PASSWORD"] = password
    if not have.get("GATEWAY_DATABASE_URL") or "GATEWAY_DB_PASSWORD" in out:
        db = conninfo_to_dict(have["DATABASE_URL"])  # its error can contain the password: see main
        where = f"{db.get('host', 'localhost')}:{db.get('port', 5432)}/{db['dbname']}"
        out["GATEWAY_DATABASE_URL"] = f"postgresql://{ROLE}:{password}@{where}"
    return out


def main() -> None:
    if not ENV.is_file():
        raise SystemExit("no .env yet: copy .env.example and fill it in first")
    text = ENV.read_text()
    have = _read(text)
    if not have.get("DATABASE_URL"):
        raise SystemExit("DATABASE_URL is empty in .env")
    try:
        new = new_values(have)
    except psycopg.ProgrammingError:
        raise SystemExit("DATABASE_URL in .env is not a valid address") from None
    password = new.get("GATEWAY_DB_PASSWORD") or have["GATEWAY_DB_PASSWORD"]
    try:
        conn = psycopg.connect(have["DATABASE_URL"])
    except psycopg.ProgrammingError:
        raise SystemExit("DATABASE_URL in .env is not a valid address") from None
    except psycopg.OperationalError:
        raise SystemExit("can't connect to the database: run `make up`, then try again") from None
    with conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,)).fetchone():
            raise SystemExit("the gateway's login doesn't exist yet: run `uv run ingest migrate`")
        # Scrambled here, so the readable password never reaches the server or its logs.
        hashed = conn.pgconn.encrypt_password(password.encode(), ROLE.encode(), b"scram-sha-256")
        conn.execute(
            sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(ROLE), hashed.decode())
        )
        if new:  # before the password is committed: a failed write must not lock the gateway out
            temporary = ENV.with_name("gateway-setup.env")
            temporary.touch(mode=0o600)
            temporary.write_text(_write(text, new))
            os.chmod(temporary, 0o600)  # it holds a signing key: for its owner only
            temporary.replace(ENV)
    print("gateway login ready;", "wrote to .env: " + ", ".join(new) if new else ".env unchanged")


if __name__ == "__main__":
    main()
