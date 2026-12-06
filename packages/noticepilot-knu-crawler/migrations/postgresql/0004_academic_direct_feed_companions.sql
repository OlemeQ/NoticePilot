BEGIN;

CREATE TABLE noticepilot.academic_source_event_binding (
  source_notice_id text PRIMARY KEY REFERENCES noticepilot.source_notice(source_notice_id),
  calendar_event_id text NOT NULL UNIQUE,
  academic_scope_id text NOT NULL CHECK (academic_scope_id = 'chuncheon_samcheok'),
  subscription_bundle text NOT NULL CHECK (subscription_bundle IN ('spring_summer', 'fall_winter', 'both')),
  projection_digest char(64) NOT NULL CHECK (projection_digest ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL,
  updated_at timestamptz NOT NULL,
  CHECK (calendar_event_id ~ '^evt_[0-9a-f]{32}$')
);

CREATE TABLE noticepilot.academic_subscription_preference (
  profile_id text NOT NULL,
  profile_revision integer NOT NULL,
  academic_scope_ids jsonb NOT NULL CHECK (jsonb_typeof(academic_scope_ids) = 'array' AND academic_scope_ids = '["chuncheon_samcheok"]'::jsonb),
  subscription_bundles jsonb NOT NULL CHECK (jsonb_typeof(subscription_bundles) = 'array' AND jsonb_array_length(subscription_bundles) >= 1),
  subscribed_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL,
  updated_at timestamptz NOT NULL,
  PRIMARY KEY (profile_id, profile_revision),
  FOREIGN KEY (profile_id, profile_revision)
    REFERENCES noticepilot.subscription_profile_revision(profile_id, profile_revision),
  CHECK (subscription_bundles <@ '["spring_summer", "fall_winter", "both"]'::jsonb)
);

COMMIT;
