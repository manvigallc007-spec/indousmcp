-- 071: organizer profiles. An account that posts for a temple, association, school or business can
-- name it; its posters then show "Posted by <org>" and it gets a public page /org/<slug> listing them.
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS org_name    TEXT;
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS org_slug    TEXT;
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS org_about   TEXT;
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS org_website TEXT;
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS org_city    TEXT;
ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS org_state   TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_user_profiles_org_slug ON user_profiles (org_slug) WHERE org_slug IS NOT NULL;
