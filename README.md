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

News needs the optional libraries and a Google Cloud project (the free BigQuery sandbox is enough;
log in with `gcloud auth application-default login`):

```bash
uv sync --extra news                                             # BigQuery client, local model
uv run ingest load news --start 2025-07-22 --end 2025-08-06      # GDELT + hurricane bulletins, UTC days
uv run ingest news --date 2025-08-06                             # that day's stories, as of 14:30 ET
```

A day's stories also need the 5 trading days before it. Each day scans about 0.65 GB; caps are in
`config/budget.yaml` and every query is logged in `bigquery_log`.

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
- News times are when GDELT first saw an article, typically about 80 minutes after publication. Some
  same-day news therefore counts for the next day ([spike](docs/notes/gdelt-spike.md)).
- News is English only, and chosen by headline words. Hurricane bulletins come from Iowa State
  University's Iowa Environmental Mesonet archive.
- `ingest status` lists official releases that were due but aren't stored. EIA and CFTC are checked
  against the release calendar. ALFRED has none, so a missing latest report shows only after 45 days
  (monthly), 10 days (weekly) or 7 days (daily).
- A day's window starts at the previous stored WTI price. If a price day is missing, `ingest status`
  says the window is wrong and `ingest news` refuses to build. On a few days (some Columbus and
  Veterans Days, for example) oil futures traded but FRED has no price; the next day's window then
  covers both, as does its price move.
- EIA stopped publishing NYMEX futures prices after 5 April 2024.
