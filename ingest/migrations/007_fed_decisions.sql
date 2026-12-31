-- Fed rate decisions, stored at the time printed on the Fed's own statement (DESIGN.md §3).
-- Only widens lists of allowed labels; no stored row changes.
ALTER TABLE evidence DROP CONSTRAINT evidence_available_at_basis_check;
ALTER TABLE evidence ADD CONSTRAINT evidence_available_at_basis_check
    CHECK (available_at_basis IN (
        'market_close_rule',
        'alfred_vintage_release_time',
        'release_calendar_rule',
        'release_calendar_rule_unverified',
        'release_calendar_override',
        'gdelt_first_seen',
        'nhc_issue_time',
        'fomc_statement_time'
    ));

-- This label puts a value before ALFRED's own date for it, so no other series may borrow it.
ALTER TABLE evidence ADD CONSTRAINT evidence_fed_basis_check
    CHECK ((series_id = 'FED_DECISION') = (available_at_basis = 'fomc_statement_time'));

-- A stored decision that is no longer in our list of statements is removed, and logged.
ALTER TABLE revisions_seen DROP CONSTRAINT revisions_seen_kind_check;
ALTER TABLE revisions_seen ADD CONSTRAINT revisions_seen_kind_check
    CHECK (kind IN ('value', 'time_moved_later', 'time_earlier_ignored', 'basis_relabelled', 'text',
                    'removed'));
