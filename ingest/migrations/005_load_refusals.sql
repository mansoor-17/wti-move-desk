-- Phase 3, step 1: what a load refused, and texts the archive changed.

-- 1. One row per storm bulletin that was refused, so that a day with a hole in it never looks like
--    a day when nothing happened. The text is kept: every later load judges it again together with
--    the rest. Otherwise a reload that lacks one of two conflicting bulletins would trust the other.
--    A bulletin that can't be dated at all gets a row on every day it may belong to.
--    Not a count per day: the count for the cutoff's own day would include bulletins sent after
--    14:30 ET, and so say something about the future.
CREATE TABLE refused_bulletins (
    source        text        NOT NULL CHECK (source = 'nhc'),
    utc_day       date        NOT NULL,
    possible_from timestamptz NOT NULL,   -- the earliest moment it can have become public
    reason        text        NOT NULL,
    text          text        NOT NULL,
    leaves_gap    boolean     NOT NULL,
    CHECK (utc_day = (possible_from AT TIME ZONE 'UTC')::date)
);
CREATE UNIQUE INDEX ON refused_bulletins (source, possible_from, md5(text));

COMMENT ON TABLE refused_bulletins IS
    'Gate by possible_from <= as_of AND leaves_gap. Days loaded before rule r3 have no rows here '
    'because nothing was recorded, not because nothing was refused.';
COMMENT ON COLUMN refused_bulletins.leaves_gap IS
    'False for a correction whose original is served: nothing is missing, and saying that a '
    'correction exists could reveal one that was sent after the cutoff.';
COMMENT ON COLUMN refused_bulletins.reason IS
    'For the operator, not for agents, like the text: it can hint at a later bulletin.';

-- 2. A download whose text differs from the stored one: the stored text stays, the other is logged.
ALTER TABLE revisions_seen DROP CONSTRAINT revisions_seen_kind_check;
ALTER TABLE revisions_seen ADD CONSTRAINT revisions_seen_kind_check
    CHECK (kind IN ('value', 'time_moved_later', 'time_earlier_ignored', 'basis_relabelled', 'text'));
ALTER TABLE revisions_seen ADD COLUMN seen_text text;
