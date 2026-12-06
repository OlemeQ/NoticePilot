BEGIN;

CREATE FUNCTION noticepilot.valid_published_notice_campus_companion(
  schema_version text,
  scope text,
  campus_ids jsonb,
  source_label text
)
RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  expected_ids jsonb := '[]'::jsonb;
BEGIN
  IF schema_version <> 'noticepilot.publishedNoticeCampusCompanion.v0.1'
     OR scope NOT IN ('specific', 'all', 'unknown')
     OR campus_ids IS NULL
     OR jsonb_typeof(campus_ids) <> 'array' THEN
    RETURN FALSE;
  END IF;
  IF source_label IS NOT NULL AND (
       char_length(source_label) NOT BETWEEN 1 AND 120
       OR source_label <> btrim(source_label)
       OR source_label ~ '[[:cntrl:]]'
       OR source_label ~ '[[:space:]]{2,}'
     ) THEN
    RETURN FALSE;
  END IF;
  IF source_label IS NULL THEN
    RETURN scope = 'unknown' AND jsonb_array_length(campus_ids) = 0;
  END IF;
  IF upper(source_label) = 'ALL' OR position('전체' IN source_label) > 0 THEN
    RETURN scope = 'all'
      AND campus_ids = '["chuncheon","samcheok","dogye","gangneung_wonju"]'::jsonb;
  END IF;

  IF position('춘천' IN source_label) > 0 THEN
    expected_ids := expected_ids || '["chuncheon"]'::jsonb;
  END IF;
  IF position('삼척' IN source_label) > 0 THEN
    expected_ids := expected_ids || '["samcheok"]'::jsonb;
  END IF;
  IF position('도계' IN source_label) > 0 THEN
    expected_ids := expected_ids || '["dogye"]'::jsonb;
  END IF;
  IF position('강릉' IN source_label) > 0 OR position('원주' IN source_label) > 0 THEN
    expected_ids := expected_ids || '["gangneung_wonju"]'::jsonb;
  END IF;

  IF jsonb_array_length(expected_ids) = 0 THEN
    RETURN scope = 'unknown' AND campus_ids = expected_ids;
  END IF;
  IF jsonb_array_length(expected_ids) = 4 THEN
    RETURN scope = 'all' AND campus_ids = expected_ids;
  END IF;
  RETURN scope = 'specific' AND campus_ids = expected_ids;
END;
$$;

CREATE FUNCTION noticepilot.valid_published_notice_campus_selection(value jsonb)
RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
STRICT
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  element jsonb;
  campus_id text;
  campus_position integer;
  prior_position integer := 0;
  count_ids integer := 0;
BEGIN
  IF jsonb_typeof(value) <> 'array' THEN
    RETURN FALSE;
  END IF;
  FOR element IN SELECT item FROM jsonb_array_elements(value) AS values(item)
  LOOP
    IF jsonb_typeof(element) <> 'string' THEN
      RETURN FALSE;
    END IF;
    campus_id := element #>> '{}';
    campus_position := CASE campus_id
      WHEN 'chuncheon' THEN 1
      WHEN 'samcheok' THEN 2
      WHEN 'dogye' THEN 3
      WHEN 'gangneung_wonju' THEN 4
      ELSE 0
    END;
    IF campus_position = 0 OR campus_position <= prior_position THEN
      RETURN FALSE;
    END IF;
    prior_position := campus_position;
    count_ids := count_ids + 1;
  END LOOP;
  RETURN count_ids BETWEEN 1 AND 4;
END;
$$;

ALTER TABLE noticepilot.published_notice_calendar_entry
  ADD COLUMN campus_schema_version text,
  ADD COLUMN campus_scope text,
  ADD COLUMN campus_ids jsonb,
  ADD COLUMN campus_source_label text,
  ADD CONSTRAINT published_notice_calendar_entry_campus_companion
    CHECK (
      (
        campus_schema_version IS NULL
        AND campus_scope IS NULL
        AND campus_ids IS NULL
        AND campus_source_label IS NULL
      )
      OR noticepilot.valid_published_notice_campus_companion(
        campus_schema_version,
        campus_scope,
        campus_ids,
        campus_source_label
      )
    );

CREATE OR REPLACE FUNCTION noticepilot.reject_published_notice_entry_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  projection_changed boolean;
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice entry deletion is forbidden';
  END IF;
  IF NEW.schema_version IS DISTINCT FROM OLD.schema_version
     OR NEW.institution_id IS DISTINCT FROM OLD.institution_id
     OR NEW.board_id IS DISTINCT FROM OLD.board_id
     OR NEW.notice_id IS DISTINCT FROM OLD.notice_id
     OR NEW.uid IS DISTINCT FROM OLD.uid
     OR NEW.first_observed_at IS DISTINCT FROM OLD.first_observed_at THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice entry identity is immutable';
  END IF;
  IF NEW.last_observed_at < OLD.last_observed_at
     OR NEW.last_changed_at < OLD.last_changed_at THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice entry timestamp regression is forbidden';
  END IF;
  projection_changed := ROW(
    NEW.summary,
    NEW.start_date,
    NEW.source_url,
    NEW.campus_schema_version,
    NEW.campus_scope,
    NEW.campus_ids,
    NEW.campus_source_label
  ) IS DISTINCT FROM ROW(
    OLD.summary,
    OLD.start_date,
    OLD.source_url,
    OLD.campus_schema_version,
    OLD.campus_scope,
    OLD.campus_ids,
    OLD.campus_source_label
  );
  IF projection_changed THEN
    IF NEW.sequence <> OLD.sequence + 1
       OR NEW.last_observed_at <= OLD.last_observed_at
       OR NEW.last_changed_at <> NEW.last_observed_at THEN
      RAISE EXCEPTION USING
        ERRCODE = '55000',
        MESSAGE = 'published notice projection change is not monotonic';
    END IF;
  ELSIF NEW.sequence <> OLD.sequence
        OR NEW.last_changed_at IS DISTINCT FROM OLD.last_changed_at THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice sequence change requires projection change';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TABLE noticepilot.published_notice_feed_campus_preference (
  feed_id text PRIMARY KEY,
  schema_version text NOT NULL,
  selected_campuses jsonb NOT NULL,
  include_all boolean NOT NULL,
  include_unknown boolean NOT NULL,
  created_at timestamptz NOT NULL,
  updated_at timestamptz NOT NULL,

  CONSTRAINT published_notice_feed_campus_preference_feed_fk
    FOREIGN KEY (feed_id)
    REFERENCES noticepilot.published_notice_feed_registration(feed_id),
  CONSTRAINT published_notice_feed_campus_preference_schema
    CHECK (schema_version = 'noticepilot.publishedNoticeCampusPreference.v0.1'),
  CONSTRAINT published_notice_feed_campus_preference_selection
    CHECK (noticepilot.valid_published_notice_campus_selection(selected_campuses)),
  CONSTRAINT published_notice_feed_campus_preference_timestamps
    CHECK (created_at = updated_at)
);

CREATE FUNCTION noticepilot.reject_published_notice_feed_campus_preference_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION USING
    ERRCODE = '55000',
    MESSAGE = 'published notice campus preference is immutable';
END;
$$;

CREATE TRIGGER reject_published_notice_feed_campus_preference_mutation
BEFORE UPDATE OR DELETE
ON noticepilot.published_notice_feed_campus_preference
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_published_notice_feed_campus_preference_mutation();

COMMIT;
