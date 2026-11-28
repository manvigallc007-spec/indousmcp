-- Coupons syndicated from a partner deals feed (first source: DealsBanana's public JSON Feed of live,
-- claimable coupons at Indian food businesses). Refreshed hourly by the `dealsbanana` agent.
--
-- Kept apart from owner_posts on purpose: these are not posted by one of OUR claimed owners, claiming
-- and the QR redemption happen on the partner's site (claim_url), and the partner's feed is the source
-- of truth for what is live. owner_content.live_offers() merges both, so every existing "offers"
-- surface (homepage, listing page, get_offers MCP tool, /deals) shows them together.
CREATE TABLE IF NOT EXISTS partner_deals (
    id                 BIGSERIAL PRIMARY KEY,
    source             TEXT        NOT NULL,          -- 'dealsbanana'
    external_id        TEXT        NOT NULL,          -- the partner's coupon id
    title              TEXT        NOT NULL,
    body               TEXT,
    coupon_type        TEXT,                          -- free_item | percent_off | bogo | ...
    business_name      TEXT,
    city               TEXT,
    state              TEXT,
    is_free            BOOLEAN,
    price_usd          NUMERIC(10,2),                 -- cost to CLAIM (0 = free)
    original_value_usd NUMERIC(10,2),
    discount_pct       NUMERIC(6,2),
    discount_amount    NUMERIC(10,2),
    remaining          INTEGER,
    expires_on         DATE,                          -- last day it can be redeemed (inclusive)
    claim_url          TEXT        NOT NULL,
    image_url          TEXT,
    published_at       TIMESTAMPTZ,
    -- Best-effort link to one of our own listings (same business, same city), so the listing page
    -- can show the deal. NULL = unmatched; the deal still shows everywhere else.
    vertical           TEXT,
    listing_id         BIGINT,
    is_live            BOOLEAN     NOT NULL DEFAULT true,   -- data-driven: still in the partner feed
    is_active          BOOLEAN     NOT NULL DEFAULT true,   -- admin pause; refresh never flips it
    last_seen_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source, external_id)
);
CREATE INDEX IF NOT EXISTS partner_deals_live_idx
    ON partner_deals (is_live, expires_on) WHERE is_active;
CREATE INDEX IF NOT EXISTS partner_deals_listing_idx
    ON partner_deals (vertical, listing_id) WHERE listing_id IS NOT NULL;
