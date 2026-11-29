-- 070: one-time "post your poster free" invitations to organizers of events we list from other
-- sources. One row per address (never invited twice); sent only when an admin presses Send.
CREATE TABLE IF NOT EXISTS post_invites (
    email       TEXT PRIMARY KEY,           -- lower-cased
    event_id    BIGINT,
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_post_invites_sent ON post_invites (sent_at DESC);
