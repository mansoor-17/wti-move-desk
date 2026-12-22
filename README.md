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

## Loading data

```bash
uv run ingest migrate                          # create tables
uv run ingest load all --start 2019-01-01      # FRED prices, ALFRED macro, EIA weekly, CFTC COT
uv run ingest status --date 2026-03-04         # rows before / inside / after that day's window
```

Every stored row carries `available_at` (UTC instant it first became public) and
`available_at_basis` (how we know). Publish-time rules live in `config/sources.yaml` and
`config/calendars/`.

## Data caveats

- WTI is the EIA **spot** price, not the futures contract. EIA doesn't publish the time of day of
  its assessment; it is treated as the 14:30 ET daily close.
- Series are snapshotted at different times (S&P 500 at the 16:00 close, VIX/OVX at 16:15, the dollar
  index from noon rates). Cross-market comparisons are reliable for direction, approximate for size.
  S&P, VIX and OVX close after the 14:30 ET window, so day T's value is not public at `as_of`.
- The broad dollar index (DTWEXBGS) is computed and revised by the Federal Reserve; stored values are
  current, not first-release.
- EIA's API serves current weekly values. Weekly stocks are rarely revised, so they are close to,
  but not guaranteed identical with, the first print.
- EIA and CFTC release times come from a rule plus verified exceptions. The rule was checked against
  the agencies' records from 2025 on; earlier rows are labelled `release_calendar_rule_unverified`.
- EIA stopped publishing NYMEX futures prices after 5 April 2024.
