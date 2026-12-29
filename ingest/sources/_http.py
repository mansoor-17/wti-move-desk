"""Small HTTP helper: timeouts, a few retries on transient errors, and errors that never echo
the request URL (it carries the API key)."""

from __future__ import annotations

import os
import time
from typing import Any

import httpx
from dotenv import load_dotenv

TIMEOUT = httpx.Timeout(60.0, connect=10.0)
TRANSIENT = {429, 500, 502, 503, 504}


def api_key(name: str) -> str:
    load_dotenv()
    key = os.environ.get(name, "").strip()
    if not key:
        raise RuntimeError(f"{name} is not set in .env")
    return key


def get_json(url: str, params: dict[str, Any], attempts: int = 4) -> Any:
    return _get(url, params, attempts).json()


def get_text(url: str, params: dict[str, Any], attempts: int = 4) -> str:
    return _get(url, params, attempts).text


def _get(url: str, params: dict[str, Any], attempts: int) -> httpx.Response:
    """Errors name the host/path and status only, never the query string."""
    where = url.split("?")[0]
    problem = "no response"
    for i in range(attempts):
        try:
            r = httpx.get(url, params=params, timeout=TIMEOUT)
        except httpx.TransportError as e:
            problem = type(e).__name__
        else:
            if r.status_code == 200:
                return r
            problem = f"HTTP {r.status_code}"
            try:  # FRED/EIA error messages describe the request, not the key
                msg = r.json().get("error_message") or r.json().get("error")
            except ValueError:
                msg = None
            if msg:
                problem += f": {str(msg)[:200]}"
            if r.status_code not in TRANSIENT:
                break
        time.sleep(2**i)
    raise RuntimeError(f"GET {where} failed: {problem}")
