BEGIN;

CREATE FUNCTION noticepilot.valid_published_notice_frontier(value jsonb)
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
  IF jsonb_typeof(value) <> 'array' OR jsonb_array_length(value) = 0 THEN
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

CREATE TABLE noticepilot.published_notice_calendar_entry (
  schema_version text NOT NULL,
  institution_id text NOT NULL,
  board_id text NOT NULL,
  notice_id text NOT NULL,
  uid text NOT NULL,
  summary text NOT NULL,
  start_date date NOT NULL,
  source_url text NOT NULL,
  sequence bigint NOT NULL,
  first_observed_at timestamptz NOT NULL,
  last_observed_at timestamptz NOT NULL,
  last_changed_at timestamptz NOT NULL,

  CONSTRAINT published_notice_calendar_entry_pk
    PRIMARY KEY (institution_id, board_id, notice_id),
  CONSTRAINT published_notice_calendar_entry_uid_unique
    UNIQUE (uid),
  CONSTRAINT published_notice_calendar_entry_schema
    CHECK (schema_version = 'noticepilot.publishedNoticeCalendarEntry.v0.1'),
  CONSTRAINT published_notice_calendar_entry_institution
    CHECK (institution_id = 'kangwon.ac.kr'),
  CONSTRAINT published_notice_calendar_entry_board
    CHECK (board_id IN ('720', '721')),
  CONSTRAINT published_notice_calendar_entry_notice_id
    CHECK (notice_id ~ '^[0-9]+$'),
  CONSTRAINT published_notice_calendar_entry_uid
    CHECK (uid ~ '^[0-9a-f]{64}@noticepilot$'),
  CONSTRAINT published_notice_calendar_entry_summary
    CHECK (char_length(summary) BETWEEN 1 AND 500),
  CONSTRAINT published_notice_calendar_entry_source_url
    CHECK (
      source_url IN (
        'https://kangwon.ac.kr/ko/bbs/' || board_id || '/detail.do?pstSn=' || notice_id,
        'https://www.kangwon.ac.kr/ko/bbs/' || board_id || '/detail.do?pstSn=' || notice_id
      )
    ),
  CONSTRAINT published_notice_calendar_entry_sequence
    CHECK (sequence >= 0),
  CONSTRAINT published_notice_calendar_entry_timestamp_order
    CHECK (
      first_observed_at <= last_changed_at
      AND last_changed_at <= last_observed_at
      AND (
        (sequence = 0 AND last_changed_at = first_observed_at)
        OR (sequence > 0 AND last_changed_at > first_observed_at)
      )
    )
);

CREATE TABLE noticepilot.published_notice_collection_checkpoint (
  schema_version text NOT NULL,
  institution_id text NOT NULL,
  board_id text NOT NULL,
  generation bigint NOT NULL,
  bootstrap_completed boolean NOT NULL,
  frontier_notice_ids jsonb NOT NULL,
  last_clean_at timestamptz NOT NULL,
  updated_at timestamptz NOT NULL,

  CONSTRAINT published_notice_collection_checkpoint_pk
    PRIMARY KEY (institution_id, board_id),
  CONSTRAINT published_notice_collection_checkpoint_schema
    CHECK (schema_version = 'noticepilot.publishedNoticeCollectionCheckpoint.v0.1'),
  CONSTRAINT published_notice_collection_checkpoint_institution
    CHECK (institution_id = 'kangwon.ac.kr'),
  CONSTRAINT published_notice_collection_checkpoint_board
    CHECK (board_id IN ('720', '721')),
  CONSTRAINT published_notice_collection_checkpoint_generation
    CHECK (generation >= 1),
  CONSTRAINT published_notice_collection_checkpoint_bootstrap
    CHECK (bootstrap_completed IS TRUE),
  CONSTRAINT published_notice_collection_checkpoint_frontier
    CHECK (noticepilot.valid_published_notice_frontier(frontier_notice_ids)),
  CONSTRAINT published_notice_collection_checkpoint_timestamp_order
    CHECK (last_clean_at = updated_at)
);

CREATE FUNCTION noticepilot.reject_published_notice_entry_mutation()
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
  projection_changed := ROW(NEW.summary, NEW.start_date, NEW.source_url)
    IS DISTINCT FROM ROW(OLD.summary, OLD.start_date, OLD.source_url);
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

CREATE TRIGGER reject_published_notice_entry_mutation
BEFORE UPDATE OR DELETE
ON noticepilot.published_notice_calendar_entry
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_published_notice_entry_mutation();

CREATE FUNCTION noticepilot.reject_published_notice_checkpoint_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice checkpoint deletion is forbidden';
  END IF;
  IF NEW.schema_version IS DISTINCT FROM OLD.schema_version
     OR NEW.institution_id IS DISTINCT FROM OLD.institution_id
     OR NEW.board_id IS DISTINCT FROM OLD.board_id
     OR NEW.bootstrap_completed IS DISTINCT FROM OLD.bootstrap_completed THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice checkpoint identity is immutable';
  END IF;
  IF NEW.generation <> OLD.generation + 1
     OR NEW.last_clean_at <= OLD.last_clean_at
     OR NEW.updated_at <= OLD.updated_at THEN
    RAISE EXCEPTION USING
      ERRCODE = '55000',
      MESSAGE = 'published notice checkpoint update is not monotonic';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER reject_published_notice_checkpoint_mutation
BEFORE UPDATE OR DELETE
ON noticepilot.published_notice_collection_checkpoint
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_published_notice_checkpoint_mutation();

CREATE INDEX published_notice_calendar_order_idx
  ON noticepilot.published_notice_calendar_entry
  (institution_id, start_date, uid);

CREATE INDEX published_notice_calendar_observed_idx
  ON noticepilot.published_notice_calendar_entry
  (institution_id, board_id, last_observed_at DESC);

COMMIT;
