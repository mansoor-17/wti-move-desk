-- pit-reviewer follow-ups (Phase 2): make the database itself refuse a wrong time in story tables.

-- 1. A build is always "as of" 14:30 New York time on its own day.
ALTER TABLE news_builds ADD CONSTRAINT news_builds_as_of_is_1430_et
    CHECK (as_of = (day + time '14:30') AT TIME ZONE 'America/New_York');

-- 2. Story tables repeat each article's time. It must be the article's real stored time. This also
--    blocks changing an article's time while a build still uses the old one (the loader deletes
--    such builds first; they are rebuilt on demand).
ALTER TABLE evidence ADD CONSTRAINT evidence_id_time_key UNIQUE (evidence_id, available_at);
ALTER TABLE news_stories ADD CONSTRAINT news_stories_real_time_fkey
    FOREIGN KEY (story_id, available_at) REFERENCES evidence (evidence_id, available_at);
ALTER TABLE news_story_articles ADD CONSTRAINT news_story_articles_real_time_fkey
    FOREIGN KEY (evidence_id, available_at) REFERENCES evidence (evidence_id, available_at);
CREATE INDEX news_story_articles_evidence_idx ON news_story_articles (evidence_id);
CREATE INDEX news_stories_story_idx ON news_stories (story_id);

-- 3. The loaded-day mark now also names the rule used to stamp and parse rows (".r1"), so that
--    changing that rule makes loaded days count as not loaded. Existing days used rule 1.
UPDATE source_loads SET filter_version = filter_version || '.r1' WHERE source = 'gdelt';

COMMENT ON TABLE news_stories IS
    'GATE BY as_of = <run as_of>, NOT by available_at <= as_of. Counts, novelty and in_window are '
    'as of this build''s as_of, so a row from a later day''s build carries later information even '
    'when its available_at is early.';
COMMENT ON TABLE news_story_articles IS 'Gate by as_of = <run as_of>, like news_stories.';
COMMENT ON TABLE source_loads IS
    'Operator bookkeeping. Row counts cover whole UTC days, including after as_of: never show them '
    'to agents; loaded yes/no is safe.';
