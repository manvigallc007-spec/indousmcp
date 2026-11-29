-- 073: business onboarding after a poster. A business poster can be linked to its directory listing;
-- listings gain the profile fields the "complete your profile" wizard collects, a completeness score,
-- and one-time reward / nudge markers. Business answers in community Q&A can name their listing.

ALTER TABLE posts ADD COLUMN IF NOT EXISTS listing_vertical TEXT;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS listing_id       BIGINT;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS link_suggested   JSONB;      -- {vertical, id, name, city, why}
ALTER TABLE posts ADD COLUMN IF NOT EXISTS link_dismissed   BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS auto_repeat      BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE posts ADD COLUMN IF NOT EXISTS offer_post_id    BIGINT;     -- owner_posts row mirrored from a promo
CREATE INDEX IF NOT EXISTS idx_posts_listing ON posts (listing_vertical, listing_id) WHERE listing_id IS NOT NULL;

DO $$
DECLARE t TEXT;
BEGIN
  FOREACH t IN ARRAY ARRAY['restaurants','temples','groceries','professionals','salons','events','apparel',
                           'sweets','studios','services','community','legal','education','realestate','finance']
  LOOP
    IF to_regclass(t) IS NOT NULL THEN
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS payment_methods TEXT[]', t);
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS catering BOOLEAN', t);
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS delivery BOOLEAN', t);
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS whatsapp TEXT', t);
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS menu_items JSONB', t);
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS profile_score SMALLINT NOT NULL DEFAULT 0', t);
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS profile_completed_at TIMESTAMPTZ', t);
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS onboard_source TEXT', t);
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS nudge_sent_at TIMESTAMPTZ', t);
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS fb_welcome_state TEXT', t);   -- queued|posted|failed
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS socials JSONB', t);
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS menu_url TEXT', t);
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS languages TEXT[]', t);
    END IF;
  END LOOP;
END $$;

ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS digest_opt_out BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS digest_sent_at TIMESTAMPTZ;

ALTER TABLE answers ADD COLUMN IF NOT EXISTS listing_vertical TEXT;
ALTER TABLE answers ADD COLUMN IF NOT EXISTS listing_id       BIGINT;
