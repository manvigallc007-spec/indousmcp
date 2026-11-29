-- 069: every poster upload attempt and how it ended (live / pending / needs_info / an error code with
-- the AI provider's message), so Admin -> Posters can show WHY an upload failed without server logs.
CREATE TABLE IF NOT EXISTS post_attempts (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    email       TEXT,
    channel     TEXT,
    outcome     TEXT        NOT NULL,      -- live | pending | needs_info | <error code>
    detail      TEXT,                      -- e.g. "backup gemini-3.8-flash: 503 high demand"
    post_id     BIGINT,
    seconds     REAL
);
CREATE INDEX IF NOT EXISTS idx_post_attempts_recent ON post_attempts (created_at DESC);
