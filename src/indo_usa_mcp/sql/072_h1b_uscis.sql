-- 072: H-1B approvals from the USCIS H-1B Employer Data Hub (free yearly CSVs). The DOL LCA file
-- (certified applications + wages) is blocked to automated downloads, so this is the source that
-- loads on its own. Approvals = petitions USCIS actually approved (initial + continuing).
ALTER TABLE h1b_sponsors ADD COLUMN IF NOT EXISTS approvals          INTEGER;
ALTER TABLE h1b_sponsors ADD COLUMN IF NOT EXISTS new_approvals      INTEGER;   -- initial (new jobs)
ALTER TABLE h1b_sponsors ADD COLUMN IF NOT EXISTS denials            INTEGER;
ALTER TABLE h1b_sponsors ADD COLUMN IF NOT EXISTS approvals_by_year  JSONB;     -- {"2019": n, ...}
ALTER TABLE h1b_sponsors ADD COLUMN IF NOT EXISTS uscis_year         TEXT;
CREATE INDEX IF NOT EXISTS h1b_sponsors_approvals_idx ON h1b_sponsors (approvals DESC NULLS LAST);
