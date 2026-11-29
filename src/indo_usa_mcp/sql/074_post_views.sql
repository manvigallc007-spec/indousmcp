-- 074: per-poster daily view counts (human visits to the poster's own page; bots and link-preview
-- fetchers skipped), so owners can see which poster brought the most visits. Aggregate only, no PII.
CREATE TABLE IF NOT EXISTS post_views (
    post_id  BIGINT NOT NULL,
    day      DATE   NOT NULL DEFAULT current_date,
    count    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (post_id, day)
);
CREATE INDEX IF NOT EXISTS idx_post_views_day ON post_views (day);
