-- 075: a listing whose website was hijacked by gambling spam keeps the old address here (for an admin
-- to restore once the business fixes it) while `website` is cleared so visitors aren't sent there.
DO $$
DECLARE t TEXT;
BEGIN
  FOREACH t IN ARRAY ARRAY['restaurants','temples','groceries','professionals','salons','events','apparel',
                           'sweets','studios','services','community','legal','education','realestate','finance']
  LOOP
    IF to_regclass(t) IS NOT NULL THEN
      EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS website_quarantined TEXT', t);
    END IF;
  END LOOP;
END $$;
