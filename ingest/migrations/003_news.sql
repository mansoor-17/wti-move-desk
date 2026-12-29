-- Phase 2: news (DESIGN.md §3, §8.2, §10.4).
-- Articles and hurricane bulletins are ordinary evidence rows, so the one gate rule
-- (available_at <= as_of) covers them. Stories are built per day, from rows seen by that day's
-- as_of only, and the CHECKs below refuse anything later even if the Python code is wrong.

-- In `public` so it is shared: tests run in throwaway schemas that are dropped afterwards.
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

ALTER TABLE evidence DROP CONSTRAINT evidence_source_check;
ALTER TABLE evidence ADD CONSTRAINT evidence_source_check
    CHECK (source IN ('fred', 'alfred', 'eia', 'cftc', 'gdelt', 'nhc'));

ALTER TABLE evidence DROP CONSTRAINT evidence_available_at_basis_check;
ALTER TABLE evidence ADD CONSTRAINT evidence_available_at_basis_check
    CHECK (available_at_basis IN (
        'market_close_rule',
        'alfred_vintage_release_time',
        'release_calendar_rule',
        'release_calendar_rule_unverified',
        'release_calendar_override',
        'gdelt_first_seen',
        'nhc_issue_time'
    ));

-- Each news source has exactly one honest basis; no other source may borrow it.
ALTER TABLE evidence ADD CONSTRAINT evidence_news_basis_check CHECK (
    (source = 'gdelt') = (available_at_basis = 'gdelt_first_seen')
    AND (source = 'nhc') = (available_at_basis = 'nhc_issue_time')
);

ALTER TABLE evidence
    ADD COLUMN embedding public.vector(384),
    ADD COLUMN embedding_model text,
    ADD CONSTRAINT evidence_embedding_model_check
        CHECK ((embedding IS NULL) = (embedding_model IS NULL));

-- One row per source and UTC day that was loaded completely. "No news" and "never loaded" must
-- not look the same.
CREATE TABLE source_loads (
    source         text        NOT NULL CHECK (source IN ('gdelt', 'nhc')),
    utc_day        date        NOT NULL,
    rows_kept      integer     NOT NULL,
    batches_seen   integer,                       -- GDELT: distinct 15-minute batches (full = 96)
    filter_version text,                          -- GDELT: which oil filter chose the rows
    loaded_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, utc_day)
);

-- Every BigQuery query, refused ones included.
CREATE TABLE bigquery_log (
    id              bigserial   PRIMARY KEY,
    purpose         text        NOT NULL,
    status          text        NOT NULL CHECK (status IN ('done', 'refused', 'failed')),
    bytes_estimated bigint      NOT NULL,
    bytes_billed    bigint      NOT NULL DEFAULT 0,
    detail          text,
    ran_at          timestamptz NOT NULL DEFAULT now()
);

-- One build per day. Rebuilt as a whole; never edited.
CREATE TABLE news_builds (
    day             date        PRIMARY KEY,
    window_start    timestamptz NOT NULL,
    as_of           timestamptz NOT NULL,
    lookback_start  timestamptz NOT NULL,
    articles        integer     NOT NULL,
    settings        jsonb       NOT NULL,          -- model, limits, filter version
    built_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (day, as_of),
    CHECK (lookback_start <= window_start AND window_start < as_of)
);

CREATE TABLE news_stories (
    day                 date        NOT NULL,
    as_of               timestamptz NOT NULL,
    story_id            text        NOT NULL,      -- the first article's evidence_id
    title               text        NOT NULL,
    available_at        timestamptz NOT NULL,      -- first seen: the first article's stamp
    available_at_basis  text        NOT NULL CHECK (available_at_basis = 'gdelt_first_seen'),
    in_window           boolean     NOT NULL,      -- true = candidate, false = background
    articles            integer     NOT NULL CHECK (articles > 0),   -- copies seen by as_of
    outlets             integer     NOT NULL CHECK (outlets > 0),
    novelty             double precision NOT NULL CHECK (novelty BETWEEN 0 AND 1),
    nearest_story_id    text,                      -- closest earlier story; explains novelty
    PRIMARY KEY (day, story_id),
    FOREIGN KEY (day, as_of) REFERENCES news_builds (day, as_of) ON DELETE CASCADE,
    CHECK (available_at <= as_of),
    CHECK ((nearest_story_id IS NULL) = (novelty = 1))
);

CREATE TABLE news_story_articles (
    day          date        NOT NULL,
    as_of        timestamptz NOT NULL,
    story_id     text        NOT NULL,
    evidence_id  text        NOT NULL REFERENCES evidence (evidence_id),
    available_at timestamptz NOT NULL,
    PRIMARY KEY (day, evidence_id),
    FOREIGN KEY (day, story_id) REFERENCES news_stories (day, story_id) ON DELETE CASCADE,
    FOREIGN KEY (day, as_of) REFERENCES news_builds (day, as_of) ON DELETE CASCADE,
    CHECK (available_at <= as_of)
);
