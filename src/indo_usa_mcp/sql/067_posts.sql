-- 067: community posters. A signed-in customer drops a poster in (web /post, Dost chat, the Gmail
-- inbox or WhatsApp); Gemini vision reads it; it goes live for at most 7 days and can be extended by
-- another 7 as often as they like (never past the event's own end). Events and classes also get an
-- `events` row (linked both ways), so every existing event surface -- /events, Dost's events answer,
-- the MCP event tools -- shows them with no extra code. Idempotent.

CREATE TABLE IF NOT EXISTS posts (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_email     TEXT        NOT NULL,
    kind            TEXT        NOT NULL DEFAULT 'event'
                    CHECK (kind IN ('event','promo','class','notice')),
    category        TEXT        NOT NULL DEFAULT 'networking'
                    CHECK (category IN ('festival','garba','music','puja','dance','workshop','kids',
                                        'sports','networking','promotion','notice')),
    title           TEXT        NOT NULL DEFAULT '',
    description     TEXT,
    title_orig      TEXT,                       -- the title as printed, when not in English
    text_orig       TEXT,                       -- all printed text in the original language
    lang            TEXT        NOT NULL DEFAULT 'en',
    start_at        TIMESTAMPTZ,
    end_at          TIMESTAMPTZ,
    recurrence      TEXT,                       -- e.g. 'Every Saturday 10:00' for classes
    online          BOOLEAN     NOT NULL DEFAULT FALSE,
    venue           TEXT,
    address         TEXT,
    city            TEXT,
    state           TEXT,
    lat             DOUBLE PRECISION,
    lng             DOUBLE PRECISION,
    phone           TEXT,
    email           TEXT,
    website         TEXT,
    organizer       TEXT,
    image_path      TEXT,
    image_w         INT,
    image_h         INT,
    image_sha256    TEXT,
    slug            TEXT        NOT NULL DEFAULT '',
    status          TEXT        NOT NULL DEFAULT 'needs_info'
                    CHECK (status IN ('needs_info','pending','live','expired','removed','rejected')),
    review_reason   TEXT,                       -- why it waits for a human (duplicate, first_post, ...)
    missing         TEXT[]      NOT NULL DEFAULT '{}',   -- fields Dost still has to ask for
    channel         TEXT        NOT NULL DEFAULT 'web'
                    CHECK (channel IN ('web','chat','email','whatsapp')),
    expires_at      TIMESTAMPTZ,
    went_live_at    TIMESTAMPTZ,
    extend_count    INT         NOT NULL DEFAULT 0,
    reminder_sent_at TIMESTAMPTZ,
    event_id        BIGINT,
    dedupe_key      TEXT,
    fb_post_id      TEXT,
    fb_state        TEXT,                       -- NULL | queued | posted | skipped | failed
    extracted       JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at        TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_posts_status_exp ON posts (status, expires_at);
CREATE INDEX IF NOT EXISTS idx_posts_owner ON posts (lower(owner_email), created_at DESC);
CREATE INDEX IF NOT EXISTS idx_posts_place ON posts (lower(city), state) WHERE status = 'live';
CREATE INDEX IF NOT EXISTS idx_posts_dedupe ON posts (dedupe_key) WHERE status IN ('live','pending');
CREATE INDEX IF NOT EXISTS idx_posts_sha ON posts (lower(owner_email), image_sha256);
CREATE INDEX IF NOT EXISTS idx_posts_title_trgm ON posts USING gin (title gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_posts_text_trgm ON posts USING gin ((coalesce(description,'') || ' ' || coalesce(text_orig,'')) gin_trgm_ops);

ALTER TABLE events ADD COLUMN IF NOT EXISTS post_id BIGINT;
CREATE INDEX IF NOT EXISTS idx_events_post ON events (post_id) WHERE post_id IS NOT NULL;

-- A WhatsApp number linked to an account. The customer sends "LINK 4821" to our number, which both
-- proves they own the phone and opens the (free) customer-initiated conversation window.
CREATE TABLE IF NOT EXISTS user_phones (
    email           TEXT        NOT NULL,
    e164            TEXT,                       -- set once verified
    link_code       TEXT        NOT NULL,       -- 4-6 digits, shown in Account settings
    code_expires_at TIMESTAMPTZ NOT NULL,
    verified_at     TIMESTAMPTZ,
    last_inbound_at TIMESTAMPTZ,                -- start of the 24h free reply window
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (email)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_user_phones_e164 ON user_phones (e164) WHERE e164 IS NOT NULL;

-- Inbound email / WhatsApp messages already handled (idempotency), and which post they belong to so
-- a reply ("it's in Edison, NJ") fills that post's missing fields.
CREATE TABLE IF NOT EXISTS post_inbound (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    channel         TEXT        NOT NULL,
    external_id     TEXT        NOT NULL,
    sender          TEXT,
    post_id         BIGINT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (channel, external_id)
);

-- Per-account overrides and earned trust (first poster approved by an admin -> later ones skip review).
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS post_daily_limit INT;
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS post_live_limit INT;
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS trusted_poster BOOLEAN NOT NULL DEFAULT FALSE;

-- Vector search over ~45k knowledge chunks was a sequential scan. HNSW (pgvector >= 0.5) makes it an
-- index lookup. Wrapped so an older pgvector simply keeps the scan instead of failing the migration.
DO $$
BEGIN
    CREATE INDEX IF NOT EXISTS idx_kb_chunks_embedding_hnsw ON kb_chunks
        USING hnsw (embedding vector_cosine_ops);
EXCEPTION WHEN others THEN
    RAISE NOTICE 'hnsw index skipped: %', SQLERRM;
END $$;
