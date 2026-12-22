-- pit-reviewer follow-ups (Phase 1).
-- 1. A release time computed by rule for a period the rule was never checked against gets its own
--    basis, so later phases can refuse to run days that depend on it.
-- 2. revisions_seen also records available_at changes: a stored time may move later on reload
--    (a corrected calendar), never earlier.

ALTER TABLE evidence DROP CONSTRAINT evidence_available_at_basis_check;
ALTER TABLE evidence ADD CONSTRAINT evidence_available_at_basis_check
    CHECK (available_at_basis IN (
        'market_close_rule',
        'alfred_vintage_release_time',
        'release_calendar_rule',
        'release_calendar_rule_unverified',
        'release_calendar_override'
    ));

ALTER TABLE release_calendar DROP CONSTRAINT release_calendar_basis_check;
ALTER TABLE release_calendar ADD CONSTRAINT release_calendar_basis_check
    CHECK (basis IN (
        'release_calendar_rule',
        'release_calendar_rule_unverified',
        'release_calendar_override'
    ));

ALTER TABLE revisions_seen
    ADD COLUMN kind text NOT NULL DEFAULT 'value'
        CHECK (kind IN ('value', 'time_moved_later', 'time_earlier_ignored', 'basis_relabelled')),
    ADD COLUMN stored_available_at timestamptz,
    ADD COLUMN seen_available_at timestamptz,
    ADD COLUMN stored_basis text,
    ADD COLUMN seen_basis text;
