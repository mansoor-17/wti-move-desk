-- Phase 1: data foundation (DESIGN.md §3, §8.2).
-- The second lock on available_at: even raw SQL that bypasses the Pydantic models can't store
-- a row without it. Agent/eval tables arrive in the phases that use them.

CREATE TABLE prices (
    series_id          text        NOT NULL,
    date               date        NOT NULL,
    value              double precision NOT NULL,
    market_time        timestamptz NOT NULL,           -- when the price was struck (market time)
    available_at       timestamptz NOT NULL,           -- UTC instant the public could see it
    available_at_basis text        NOT NULL
        CHECK (available_at_basis IN ('market_close_rule')),
    source             text        NOT NULL DEFAULT 'fred',
    ingested_at        timestamptz NOT NULL DEFAULT now(),  -- when WE stored it (bitemporal)
    PRIMARY KEY (series_id, date),
    CHECK (available_at >= market_time)
);

CREATE TABLE evidence (
    evidence_id        text        PRIMARY KEY,         -- deterministic, e.g. eia:WCESTUS1:2026-02-27
    source             text        NOT NULL CHECK (source IN ('fred', 'alfred', 'eia', 'cftc')),
    series_id          text        NOT NULL,
    period_start       date        NOT NULL,
    period_end         date        NOT NULL,
    value              double precision,
    unit               text,
    available_at       timestamptz NOT NULL,
    available_at_basis text        NOT NULL CHECK (available_at_basis IN (
        'market_close_rule',
        'alfred_vintage_release_time',
        'release_calendar_rule',
        'release_calendar_override'
    )),
    payload_json       jsonb       NOT NULL DEFAULT '{}'::jsonb,
    title              text,
    url                text,
    ingested_at        timestamptz NOT NULL DEFAULT now(),
    CHECK (period_end >= period_start),
    -- Nothing describing a period can be public before that period's last day begins (New York).
    CHECK (available_at >= (period_end::timestamp AT TIME ZONE 'America/New_York'))
);

CREATE INDEX evidence_available_at_idx ON evidence (available_at);
CREATE INDEX evidence_source_series_idx ON evidence (source, series_id, period_end);
CREATE INDEX prices_available_at_idx ON prices (available_at);

CREATE TABLE release_calendar (
    source       text        NOT NULL CHECK (source IN ('eia_wpsr', 'cftc_cot')),
    period       date        NOT NULL,                  -- data reference date (week ending / as-of)
    scheduled_at timestamptz NOT NULL,
    actual_at    timestamptz,                           -- set when a verified exception is known
    basis        text        NOT NULL
        CHECK (basis IN ('release_calendar_rule', 'release_calendar_override')),
    note         text,
    PRIMARY KEY (source, period)
);

-- Values seen on a later load that differ from the stored (first-seen) value.
-- The stored row is never overwritten; this is the audit trail (ADR-004 material).
CREATE TABLE revisions_seen (
    id           bigserial   PRIMARY KEY,
    table_name   text        NOT NULL,
    row_key      text        NOT NULL,
    stored_value double precision,
    seen_value   double precision,
    seen_at      timestamptz NOT NULL DEFAULT now()
);
