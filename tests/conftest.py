"""Shared fixtures. DB tests run in a throwaway schema and skip cleanly when no Postgres is up,
so `make check` needs no Docker; CI provides a Postgres service so they always run there."""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from dotenv import load_dotenv

from ingest import db as ingest_db


def _unavailable(reason: str):
    # In CI (REQUIRE_DB=1) a missing database is a failure, never a silent skip.
    if os.environ.get("REQUIRE_DB") == "1":
        pytest.fail(f"DB tests required but {reason}")
    pytest.skip(reason)


@pytest.fixture
def conn():
    load_dotenv()
    url = os.environ.get("DATABASE_URL")
    if not url:
        _unavailable("DATABASE_URL not set")
    try:
        c = psycopg.connect(url, connect_timeout=3)
    except psycopg.OperationalError as e:
        _unavailable(f"Postgres not reachable ({type(e).__name__}); run `make up`")
    schema = f"test_{uuid.uuid4().hex[:12]}"
    c.execute(f'CREATE SCHEMA "{schema}"')
    c.execute(f'SET search_path TO "{schema}"')
    c.commit()
    ingest_db.migrate(c)
    try:
        yield c
    finally:
        c.rollback()
        c.execute(f'DROP SCHEMA "{schema}" CASCADE')
        c.commit()
        c.close()
