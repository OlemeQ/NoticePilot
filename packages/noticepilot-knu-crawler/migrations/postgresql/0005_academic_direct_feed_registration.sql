BEGIN;

CREATE TABLE noticepilot.academic_direct_feed_registration (
  feed_id text PRIMARY KEY REFERENCES noticepilot.subscription_feed(feed_id) ON DELETE CASCADE,
  profile_id text NOT NULL UNIQUE REFERENCES noticepilot.subscription_profile_head(profile_id),
  created_at timestamptz NOT NULL
);

CREATE UNIQUE INDEX subscription_feed_token_hash_unique_idx
ON noticepilot.subscription_feed(token_hash_sha256)
WHERE token_hash_sha256 IS NOT NULL;

ALTER TABLE noticepilot.academic_subscription_preference
ADD CONSTRAINT academic_subscription_preference_user_bundles
CHECK (subscription_bundles IN (
  '["spring_summer"]'::jsonb,
  '["fall_winter"]'::jsonb,
  '["spring_summer", "fall_winter"]'::jsonb
));

COMMIT;
