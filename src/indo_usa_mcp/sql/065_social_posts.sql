-- Automated social media posts (Facebook Page first). The `social_poster` agent writes one row per
-- platform/slot/day: 4 slots a day (morning briefing, deal of the day, spotlight, evening).
-- UNIQUE(platform, slot, post_date) is the guard against double-posting: the agent claims the row
-- (status 'pending') BEFORE calling the platform, so two workers can never both post a slot.
CREATE TABLE IF NOT EXISTS social_posts (
    id           BIGSERIAL PRIMARY KEY,
    platform     TEXT        NOT NULL,                 -- 'facebook'
    slot         TEXT        NOT NULL,                 -- morning | deal | spotlight | evening
    post_date    DATE        NOT NULL,                 -- the slot's local date (SOCIAL_TIMEZONE)
    ref_key      TEXT,                                 -- what was posted, e.g. 'deal:<id>', 'article:<slug>'
    message      TEXT,
    link         TEXT,
    status       TEXT        NOT NULL DEFAULT 'pending', -- pending | posted | draft | skipped | failed
    external_id  TEXT,                                 -- the platform's post id
    error        TEXT,                                 -- why it failed / was skipped
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    posted_at    TIMESTAMPTZ,
    UNIQUE (platform, slot, post_date)
);
CREATE INDEX IF NOT EXISTS social_posts_ref_idx ON social_posts (platform, ref_key, created_at DESC);
