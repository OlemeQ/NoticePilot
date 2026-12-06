BEGIN;

ALTER TABLE noticepilot.published_notice_calendar_entry
  DROP CONSTRAINT published_notice_calendar_entry_board,
  ADD CONSTRAINT published_notice_calendar_entry_board
    CHECK (board_id IN ('504', '715', '717', '719', '720', '721'));

ALTER TABLE noticepilot.published_notice_collection_checkpoint
  DROP CONSTRAINT published_notice_collection_checkpoint_board,
  ADD CONSTRAINT published_notice_collection_checkpoint_board
    CHECK (board_id IN ('504', '715', '717', '719', '720', '721'));

CREATE OR REPLACE FUNCTION noticepilot.valid_published_notice_frontier(value jsonb)
RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
STRICT
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  element jsonb;
  notice_id text;
  seen_notice_ids text[] := ARRAY[]::text[];
BEGIN
  IF jsonb_typeof(value) <> 'array' OR jsonb_array_length(value) <> 3 THEN
    RETURN FALSE;
  END IF;
  FOR element IN SELECT item FROM jsonb_array_elements(value) AS items(item)
  LOOP
    IF jsonb_typeof(element) <> 'string' THEN
      RETURN FALSE;
    END IF;
    notice_id := element #>> '{}';
    IF notice_id !~ '^[0-9]+$' OR notice_id = ANY(seen_notice_ids) THEN
      RETURN FALSE;
    END IF;
    seen_notice_ids := array_append(seen_notice_ids, notice_id);
  END LOOP;
  RETURN TRUE;
END;
$$;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1
    FROM noticepilot.published_notice_collection_checkpoint
    WHERE NOT noticepilot.valid_published_notice_frontier(frontier_notice_ids)
  ) THEN
    RAISE EXCEPTION USING
      ERRCODE = '23514',
      MESSAGE = 'published notice checkpoint frontier is invalid for migration 13';
  END IF;
END;
$$;

CREATE TABLE noticepilot.published_notice_feed_campus_preference_revision (
  feed_id text NOT NULL,
  preference_revision bigint NOT NULL,
  revision_schema_version text NOT NULL,
  preference_schema_version text NOT NULL,
  selected_campuses jsonb NOT NULL,
  include_all boolean NOT NULL,
  include_unknown boolean NOT NULL,
  preference_payload jsonb NOT NULL,
  payload_fingerprint_sha256 text NOT NULL,
  created_at timestamptz NOT NULL,

  CONSTRAINT published_notice_feed_campus_preference_revision_pk
    PRIMARY KEY (feed_id, preference_revision),
  CONSTRAINT published_notice_feed_campus_preference_revision_feed_fk
    FOREIGN KEY (feed_id)
    REFERENCES noticepilot.published_notice_feed_registration(feed_id),
  CONSTRAINT published_notice_feed_campus_preference_revision_number
    CHECK (preference_revision >= 1),
  CONSTRAINT published_notice_feed_campus_preference_revision_schema
    CHECK (
      revision_schema_version
        = 'noticepilot.publishedNoticeCampusPreferenceRevision.v0.1'
      AND preference_schema_version
        = 'noticepilot.publishedNoticeCampusPreference.v0.1'
    ),
  CONSTRAINT published_notice_feed_campus_preference_revision_selection
    CHECK (noticepilot.valid_published_notice_campus_selection(selected_campuses)),
  CONSTRAINT published_notice_feed_campus_preference_revision_payload
    CHECK (
      preference_payload = jsonb_build_object(
        'schemaVersion', preference_schema_version,
        'selectedCampuses', selected_campuses,
        'includeAll', include_all,
        'includeUnknown', include_unknown
      )
    ),
  CONSTRAINT published_notice_feed_campus_preference_revision_fingerprint
    CHECK (
      payload_fingerprint_sha256 ~ '^[0-9a-f]{64}$'
      AND payload_fingerprint_sha256 = pg_catalog.encode(
        pg_catalog.sha256(
          pg_catalog.convert_to(preference_payload::text, 'UTF8')
        ),
        'hex'
      )
    )
);

CREATE FUNCTION noticepilot.bind_published_notice_campus_preference_revision_digest()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  NEW.payload_fingerprint_sha256 := pg_catalog.encode(
    pg_catalog.sha256(
      pg_catalog.convert_to(NEW.preference_payload::text, 'UTF8')
    ),
    'hex'
  );
  RETURN NEW;
END;
$$;

CREATE TRIGGER bind_published_notice_campus_preference_revision_digest
BEFORE INSERT
ON noticepilot.published_notice_feed_campus_preference_revision
FOR EACH ROW
EXECUTE FUNCTION noticepilot.bind_published_notice_campus_preference_revision_digest();

CREATE FUNCTION noticepilot.reject_published_notice_campus_preference_revision_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION USING
    ERRCODE = '55000',
    MESSAGE = 'published notice campus preference revision is immutable';
END;
$$;

CREATE TRIGGER reject_published_notice_campus_preference_revision_mutation
BEFORE UPDATE OR DELETE
ON noticepilot.published_notice_feed_campus_preference_revision
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_published_notice_campus_preference_revision_mutation();

CREATE TABLE noticepilot.published_notice_feed_campus_preference_head (
  feed_id text PRIMARY KEY,
  current_revision bigint NOT NULL,
  updated_at timestamptz NOT NULL,

  CONSTRAINT published_notice_feed_campus_preference_head_revision
    CHECK (current_revision >= 1),
  CONSTRAINT published_notice_feed_campus_preference_head_revision_fk
    FOREIGN KEY (feed_id, current_revision)
    REFERENCES noticepilot.published_notice_feed_campus_preference_revision(
      feed_id,
      preference_revision
    )
    DEFERRABLE INITIALLY DEFERRED
);

CREATE FUNCTION noticepilot.enforce_published_notice_campus_preference_head_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice campus preference head deletion is forbidden';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.current_revision <> 1 THEN
      RAISE EXCEPTION USING
        ERRCODE = '55000',
        MESSAGE = 'published notice campus preference head insert is invalid';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.feed_id IS DISTINCT FROM OLD.feed_id
     OR NEW.current_revision <> OLD.current_revision + 1
     OR NEW.updated_at <= OLD.updated_at THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice campus preference head update is not monotonic';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER enforce_published_notice_campus_preference_head_mutation
BEFORE INSERT OR UPDATE OR DELETE
ON noticepilot.published_notice_feed_campus_preference_head
FOR EACH ROW
EXECUTE FUNCTION noticepilot.enforce_published_notice_campus_preference_head_mutation();

INSERT INTO noticepilot.published_notice_feed_campus_preference_revision (
  feed_id,
  preference_revision,
  revision_schema_version,
  preference_schema_version,
  selected_campuses,
  include_all,
  include_unknown,
  preference_payload,
  payload_fingerprint_sha256,
  created_at
)
SELECT
  feed_id,
  1,
  'noticepilot.publishedNoticeCampusPreferenceRevision.v0.1',
  schema_version,
  selected_campuses,
  include_all,
  include_unknown,
  jsonb_build_object(
    'schemaVersion', schema_version,
    'selectedCampuses', selected_campuses,
    'includeAll', include_all,
    'includeUnknown', include_unknown
  ),
  repeat('0', 64),
  created_at
FROM noticepilot.published_notice_feed_campus_preference
ORDER BY feed_id;

INSERT INTO noticepilot.published_notice_feed_campus_preference_head (
  feed_id,
  current_revision,
  updated_at
)
SELECT feed_id, 1, created_at
FROM noticepilot.published_notice_feed_campus_preference_revision
WHERE preference_revision = 1
ORDER BY feed_id;

COMMIT;
