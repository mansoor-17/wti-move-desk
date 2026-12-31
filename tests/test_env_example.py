"""Phase 0 smoke test: .env.example lists every Phase 0 key and contains no values (rule 10)."""

from pathlib import Path

ENV_EXAMPLE = Path(__file__).resolve().parent.parent / ".env.example"

EXPECTED_KEYS = {
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_DB",
    "POSTGRES_PORT",
    "DATABASE_URL",
    "RUN_TOKEN_PRIVATE_KEY",
    "RUN_TOKEN_PUBLIC_KEY",
    "GATEWAY_DB_PASSWORD",
    "GATEWAY_DATABASE_URL",
    "FRED_API_KEY",
    "EIA_API_KEY",
    "GOOGLE_CLOUD_PROJECT",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_HOST",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
}


def parse() -> dict[str, str]:
    pairs = {}
    for line in ENV_EXAMPLE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        pairs[key.strip()] = value.strip()
    return pairs


def test_all_keys_listed() -> None:
    assert EXPECTED_KEYS <= set(parse())


def test_no_values_committed() -> None:
    filled = {k: v for k, v in parse().items() if v}
    assert not filled, f".env.example must not contain values: {sorted(filled)}"
