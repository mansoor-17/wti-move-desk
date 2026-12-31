-- Phase 3: the second lock on the cutoff (DESIGN.md §4.1). The gateway filters by as_of itself; here
-- Postgres hides the same rows from the gateway's login, so one forgotten filter can't leak.
-- It guards against mistakes, not a hijacked gateway: the gateway tells Postgres the date.

-- Roles belong to the whole server, not one database or schema, and tests run these migrations in
-- throwaway schemas. So: tolerate an existing role, and never set a password here.
DO $$
BEGIN
    CREATE ROLE wti_gateway NOLOGIN;
EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL;
END $$;
DO $$
BEGIN
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO wti_gateway', current_schema());
END $$;

-- The run's cutoff, set by the gateway for one transaction. Not set (NULL) or left over from an
-- earlier transaction (an empty string): the result is NULL, every comparison fails, no rows.
CREATE FUNCTION gate_as_of() RETURNS timestamptz LANGUAGE sql STABLE
    AS $$ SELECT nullif(current_setting('gate.as_of', true), '')::timestamptz $$;

-- Only the columns the tools need. Left out on purpose: load times, web links, embeddings, row counts.
-- Tables not named here (revisions_seen, release_calendar, bigquery_log, ...) stay closed.
GRANT SELECT (series_id, date, value, market_time, available_at, available_at_basis)
    ON prices TO wti_gateway;
GRANT SELECT (evidence_id, source, series_id, period_start, period_end, value, unit, available_at,
              available_at_basis, payload_json, title)
    ON evidence TO wti_gateway;
GRANT SELECT (day, window_start, as_of, lookback_start, settings) ON news_builds TO wti_gateway;
GRANT SELECT (day, as_of, story_id, title, available_at, available_at_basis, in_window, articles,
              outlets, novelty, nearest_story_id)
    ON news_stories TO wti_gateway;
GRANT SELECT (source, utc_day, filter_version) ON source_loads TO wti_gateway;
GRANT SELECT (source, utc_day, possible_from, leaves_gap) ON refused_bulletins TO wti_gateway;

-- Row security doesn't apply to the tables' owner, so loading is unaffected.
ALTER TABLE prices ENABLE ROW LEVEL SECURITY;
CREATE POLICY gate ON prices FOR SELECT TO wti_gateway
    USING (available_at <= gate_as_of());

-- A release time nobody confirmed counts only once it is 90 days old (gateway/cutoff.py).
ALTER TABLE evidence ENABLE ROW LEVEL SECURITY;
CREATE POLICY gate ON evidence FOR SELECT TO wti_gateway
    USING (available_at <= gate_as_of()
           AND (available_at_basis <> 'release_calendar_rule_unverified'
                OR available_at < gate_as_of() - interval '2160 hours'));

-- "=", not "<=": a later day's build holds later copy counts, even for an old story (migration 004).
ALTER TABLE news_builds ENABLE ROW LEVEL SECURITY;
CREATE POLICY gate ON news_builds FOR SELECT TO wti_gateway USING (as_of = gate_as_of());
ALTER TABLE news_stories ENABLE ROW LEVEL SECURITY;
CREATE POLICY gate ON news_stories FOR SELECT TO wti_gateway USING (as_of = gate_as_of());

ALTER TABLE source_loads ENABLE ROW LEVEL SECURITY;
CREATE POLICY gate ON source_loads FOR SELECT TO wti_gateway
    USING (utc_day <= (gate_as_of() AT TIME ZONE 'UTC')::date);
ALTER TABLE refused_bulletins ENABLE ROW LEVEL SECURITY;
CREATE POLICY gate ON refused_bulletins FOR SELECT TO wti_gateway
    USING (possible_from <= gate_as_of() AND leaves_gap);
