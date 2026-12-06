BEGIN;

-- Preserve the existing jsonb preference representation and timestamptz audit columns.

ALTER TABLE noticepilot.academic_subscription_preference
DROP CONSTRAINT
  academic_subscription_preference_academic_scope_ids_check;

ALTER TABLE noticepilot.academic_subscription_preference
ADD CONSTRAINT
  academic_subscription_preference_academic_scope_ids_check
CHECK (
  jsonb_typeof(academic_scope_ids) = 'array'
  AND academic_scope_ids IN (
    '["chuncheon_samcheok"]'::jsonb,
    '["gangneung_wonju"]'::jsonb,
    '["chuncheon_samcheok", "gangneung_wonju"]'::jsonb
  )
);

COMMIT;
