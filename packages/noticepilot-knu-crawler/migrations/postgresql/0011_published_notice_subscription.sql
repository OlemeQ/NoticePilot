BEGIN;

ALTER TABLE noticepilot.subscription_feed
ADD CONSTRAINT subscription_feed_feed_profile_unique
UNIQUE (feed_id, profile_id);

CREATE TABLE noticepilot.published_notice_feed_registration (
  feed_id text PRIMARY KEY,
  profile_id text NOT NULL,
  created_at timestamptz NOT NULL,

  CONSTRAINT published_notice_feed_registration_profile_unique
    UNIQUE (profile_id),
  CONSTRAINT published_notice_feed_registration_feed_profile_fk
    FOREIGN KEY (feed_id, profile_id)
    REFERENCES noticepilot.subscription_feed(feed_id, profile_id),
  CONSTRAINT published_notice_feed_registration_profile_fk
    FOREIGN KEY (profile_id)
    REFERENCES noticepilot.subscription_profile_head(profile_id)
);

CREATE FUNCTION noticepilot.validate_published_notice_feed_registration()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  profile_payload jsonb;
  feed_status text;
  feed_token_hash text;
  feed_token_prefix text;
  feed_snapshot_id text;
  feed_etag text;
  feed_calendar_name text;
BEGIN
  SELECT p.payload,
         f.status,
         f.token_hash_sha256,
         f.token_prefix,
         f.current_snapshot_id,
         f.etag,
         f.calendar_name
  INTO profile_payload,
       feed_status,
       feed_token_hash,
       feed_token_prefix,
       feed_snapshot_id,
       feed_etag,
       feed_calendar_name
  FROM noticepilot.subscription_feed AS f
  JOIN noticepilot.subscription_profile_head AS h
    ON h.profile_id = f.profile_id
  JOIN noticepilot.subscription_profile_revision AS p
    ON p.profile_id = h.profile_id
   AND p.profile_revision = h.current_revision
  WHERE f.feed_id = NEW.feed_id
    AND f.profile_id = NEW.profile_id
    AND h.status = 'active'
    AND p.status = 'active';

  IF profile_payload IS NULL
     OR jsonb_typeof(profile_payload) <> 'object'
     OR profile_payload->>'schemaVersion'
        <> 'noticepilot.publishedNoticeSubscriptionProfile.v0.1'
     OR feed_status <> 'active'
     OR feed_token_hash IS NULL
     OR feed_token_prefix IS NOT NULL
     OR feed_snapshot_id IS NOT NULL
     OR feed_etag IS NOT NULL
     OR feed_calendar_name IS DISTINCT FROM profile_payload->>'calendarName' THEN
    RAISE EXCEPTION USING
      ERRCODE = '23514',
      MESSAGE = 'published notice feed registration is invalid';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER validate_published_notice_feed_registration
BEFORE INSERT
ON noticepilot.published_notice_feed_registration
FOR EACH ROW
EXECUTE FUNCTION noticepilot.validate_published_notice_feed_registration();

CREATE FUNCTION noticepilot.reject_published_notice_feed_registration_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION USING
    ERRCODE = '55000',
    MESSAGE = 'published notice feed registration is immutable';
END;
$$;

CREATE TRIGGER reject_published_notice_feed_registration_mutation
BEFORE UPDATE OR DELETE
ON noticepilot.published_notice_feed_registration
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_published_notice_feed_registration_mutation();

CREATE FUNCTION noticepilot.reject_published_notice_profile_revision_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF OLD.payload->>'schemaVersion'
       = 'noticepilot.publishedNoticeSubscriptionProfile.v0.1'
     OR (
       TG_OP = 'UPDATE'
       AND NEW.payload->>'schemaVersion'
         = 'noticepilot.publishedNoticeSubscriptionProfile.v0.1'
     ) THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice subscription profile revision is immutable';
  END IF;
  IF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER reject_published_notice_profile_revision_mutation
BEFORE UPDATE OR DELETE
ON noticepilot.subscription_profile_revision
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_published_notice_profile_revision_mutation();

CREATE FUNCTION noticepilot.enforce_published_notice_feed_shape()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM noticepilot.published_notice_feed_registration AS registration
    WHERE registration.feed_id = OLD.feed_id
  ) THEN
    IF TG_OP = 'DELETE' THEN
      RETURN OLD;
    END IF;
    RETURN NEW;
  END IF;

  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice subscription feed deletion is forbidden';
  END IF;

  IF NEW.feed_id IS DISTINCT FROM OLD.feed_id
     OR NEW.profile_id IS DISTINCT FROM OLD.profile_id
     OR NEW.created_at IS DISTINCT FROM OLD.created_at
     OR NEW.current_snapshot_id IS NOT NULL
     OR NEW.etag IS NOT NULL
     OR NEW.token_prefix IS NOT NULL
     OR NEW.token_hash_sha256 IS NULL
     OR NEW.status NOT IN ('active', 'revoked')
     OR NEW.updated_at < OLD.updated_at
     OR NEW.token_rotated_at < OLD.token_rotated_at THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice subscription feed shape is invalid';
  END IF;

  IF NEW.token_hash_sha256 IS DISTINCT FROM OLD.token_hash_sha256 THEN
    IF NEW.token_rotated_at <= OLD.token_rotated_at OR NEW.status <> 'active' THEN
      RAISE EXCEPTION USING
        ERRCODE = '55000',
        MESSAGE = 'published notice capability rotation is invalid';
    END IF;
  ELSIF NEW.token_rotated_at IS DISTINCT FROM OLD.token_rotated_at THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice capability timestamp changed without rotation';
  END IF;

  IF OLD.status = 'revoked' AND NEW.status = 'active'
     AND NEW.token_hash_sha256 IS NOT DISTINCT FROM OLD.token_hash_sha256 THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice feed reactivation requires token rotation';
  END IF;

  RETURN NEW;
END;
$$;

CREATE TRIGGER enforce_published_notice_feed_shape
BEFORE UPDATE OR DELETE
ON noticepilot.subscription_feed
FOR EACH ROW
EXECUTE FUNCTION noticepilot.enforce_published_notice_feed_shape();

CREATE INDEX published_notice_feed_registration_created_idx
ON noticepilot.published_notice_feed_registration(created_at, feed_id);

COMMIT;
