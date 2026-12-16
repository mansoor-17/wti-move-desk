# WTI Move Desk

Name a trading day, get a short memo explaining why the WTI oil price moved that day — using only
evidence that was public before the move, with a source on every claim.

Design: see [DESIGN.md](DESIGN.md). Decision records: [docs/adr/](docs/adr/).

## Quickstart

```bash
cp .env.example .env   # fill in your own keys; .env is git-ignored
make up                # start Postgres 16 + pgvector
make check             # lint + tests
make down
```

No raw data is committed; fetch it with your own free API keys.
