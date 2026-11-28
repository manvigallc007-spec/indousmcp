-- 066: the accounts + add-your-business redesign.
--
-- 1. Ownership claims gain the HOW: method ('email' = code sent to the on-file address, 'domain' =
--    the owner signed in with an email on the business's own website domain, 'proof' = uploaded a
--    document for admin review, 'admin' = set by hand), the proof file, and a note for the reviewer.
--    `channel` keeps its old CHECK list; `method` is the new, richer field.
ALTER TABLE claims ADD COLUMN IF NOT EXISTS method      TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS proof_path  TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS note        TEXT;
ALTER TABLE claims ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_claims_pending_proof ON claims (created_at DESC)
    WHERE status = 'pending' AND method = 'proof';
CREATE INDEX IF NOT EXISTS idx_claims_owner ON claims (lower(owner_email)) WHERE status = 'claimed';

-- 2. Customer messages / leads: a visitor writes to a business from its listing page; the owner reads
--    and answers from their dashboard (and is emailed when the listing has an address on file).
CREATE TABLE IF NOT EXISTS listing_messages (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    vertical      TEXT        NOT NULL,
    listing_id    BIGINT      NOT NULL,
    sender_name   TEXT,
    sender_email  TEXT        NOT NULL,
    sender_phone  TEXT,
    body          TEXT        NOT NULL,
    status        TEXT        NOT NULL DEFAULT 'new' CHECK (status IN ('new','read','replied','spam')),
    ip_hash       TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    read_at       TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_listing_messages_listing ON listing_messages (vertical, listing_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_listing_messages_new ON listing_messages (status) WHERE status = 'new';

-- 3. Submissions remember whether they were published instantly (clean, complete, clearly-Indian) or
--    waited for a human, so the owner dashboard and admin can say which.
ALTER TABLE submissions ADD COLUMN IF NOT EXISTS auto_published BOOLEAN NOT NULL DEFAULT FALSE;
