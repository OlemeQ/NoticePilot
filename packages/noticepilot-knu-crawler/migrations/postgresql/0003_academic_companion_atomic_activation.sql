BEGIN;

CREATE SCHEMA IF NOT EXISTS noticepilot;

CREATE TABLE noticepilot.academic_calendar_event_activation (
  revision_id text PRIMARY KEY,
  calendar_event_id text NOT NULL,
  previous_revision_id text,
  head_generation bigint NOT NULL,
  event_payload jsonb NOT NULL,
  revision_payload jsonb NOT NULL,
  authority_payload jsonb NOT NULL,
  event_digest text NOT NULL,
  revision_digest text NOT NULL,
  authority_digest text NOT NULL,
  recorded_at timestamptz NOT NULL,

  CONSTRAINT academic_calendar_event_activation_event_id_format
    CHECK (calendar_event_id ~ '^evt_[0-9a-f]{32}$'),
  CONSTRAINT academic_calendar_event_activation_revision_id_format
    CHECK (revision_id ~ '^evrev_[0-9a-f]{32}$'),
  CONSTRAINT academic_calendar_event_activation_previous_revision_format
    CHECK (
      previous_revision_id IS NULL
      OR previous_revision_id ~ '^evrev_[0-9a-f]{32}$'
    ),
  CONSTRAINT academic_calendar_event_activation_generation_positive
    CHECK (head_generation >= 1),
  CONSTRAINT academic_calendar_event_activation_event_schema
    CHECK (
      event_payload->>'schemaVersion'
      = 'noticepilot.calendarEventRegistryEvent.v0.1'
    ),
  CONSTRAINT academic_calendar_event_activation_event_identity
    CHECK (
      event_payload->>'calendarEventId' = calendar_event_id
      AND event_payload->>'activeRevisionId' = revision_id
    ),
  CONSTRAINT academic_calendar_event_activation_revision_schema
    CHECK (
      revision_payload->>'schemaVersion'
      = 'noticepilot.calendarEventRevision.v0.1'
    ),
  CONSTRAINT academic_calendar_event_activation_revision_identity
    CHECK (
      revision_payload->>'revisionId' = revision_id
      AND revision_payload->>'calendarEventId' = calendar_event_id
    ),
  CONSTRAINT academic_calendar_event_activation_revision_active
    CHECK (revision_payload->>'active' = 'true'),
  CONSTRAINT academic_calendar_event_activation_authority_schema
    CHECK (
      authority_payload->>'schemaVersion'
      = 'noticepilot.academicCalendarRevisionAuthority.v0.1'
    ),
  CONSTRAINT academic_calendar_event_activation_authority_identity
    CHECK (
      authority_payload->>'calendarEventId' = calendar_event_id
      AND authority_payload->>'calendarEventRevisionId' = revision_id
    ),
  CONSTRAINT academic_calendar_event_activation_authority_domain
    CHECK (
      authority_payload->>'reconciliationDomain'
      = 'official_academic_calendar'
    ),
  CONSTRAINT academic_calendar_event_activation_event_digest_format
    CHECK (event_digest ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_calendar_event_activation_revision_digest_format
    CHECK (revision_digest ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_calendar_event_activation_authority_digest_format
    CHECK (authority_digest ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_calendar_event_activation_event_revision_unique
    UNIQUE (calendar_event_id, revision_id),
  CONSTRAINT academic_calendar_event_activation_generation_unique
    UNIQUE (calendar_event_id, head_generation)
);

ALTER TABLE noticepilot.academic_calendar_event_activation
  ADD CONSTRAINT academic_calendar_event_activation_previous_revision_fk
  FOREIGN KEY (calendar_event_id, previous_revision_id)
  REFERENCES noticepilot.academic_calendar_event_activation (
    calendar_event_id,
    revision_id
  )
  DEFERRABLE INITIALLY DEFERRED;

CREATE FUNCTION noticepilot.bind_academic_calendar_event_activation_digests()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  NEW.event_digest := pg_catalog.encode(
    pg_catalog.sha256(
      pg_catalog.convert_to(NEW.event_payload::text, 'UTF8')
    ),
    'hex'
  );
  NEW.revision_digest := pg_catalog.encode(
    pg_catalog.sha256(
      pg_catalog.convert_to(NEW.revision_payload::text, 'UTF8')
    ),
    'hex'
  );
  NEW.authority_digest := pg_catalog.encode(
    pg_catalog.sha256(
      pg_catalog.convert_to(NEW.authority_payload::text, 'UTF8')
    ),
    'hex'
  );
  RETURN NEW;
END;
$$;

CREATE TRIGGER academic_calendar_event_activation_bind_digests
BEFORE INSERT
ON noticepilot.academic_calendar_event_activation
FOR EACH ROW
EXECUTE FUNCTION noticepilot.bind_academic_calendar_event_activation_digests();

CREATE TABLE noticepilot.academic_calendar_event_head (
  calendar_event_id text PRIMARY KEY,
  active_revision_id text NOT NULL UNIQUE,
  head_generation bigint NOT NULL,
  updated_at timestamptz NOT NULL,

  CONSTRAINT academic_calendar_event_head_event_id_format
    CHECK (calendar_event_id ~ '^evt_[0-9a-f]{32}$'),
  CONSTRAINT academic_calendar_event_head_revision_id_format
    CHECK (active_revision_id ~ '^evrev_[0-9a-f]{32}$'),
  CONSTRAINT academic_calendar_event_head_generation_positive
    CHECK (head_generation >= 1),
  CONSTRAINT academic_calendar_event_head_activation_fk
    FOREIGN KEY (calendar_event_id, active_revision_id)
    REFERENCES noticepilot.academic_calendar_event_activation (
      calendar_event_id,
      revision_id
    )
    DEFERRABLE INITIALLY DEFERRED
);

CREATE FUNCTION noticepilot.reject_academic_calendar_event_activation_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION
    USING
      ERRCODE = '55000',
      MESSAGE = 'academic activation history is immutable';
END;
$$;

CREATE TRIGGER reject_academic_calendar_event_activation_update_delete
BEFORE UPDATE OR DELETE
ON noticepilot.academic_calendar_event_activation
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_academic_calendar_event_activation_mutation();

CREATE INDEX academic_calendar_event_activation_history_idx
ON noticepilot.academic_calendar_event_activation (
  calendar_event_id,
  head_generation DESC
);

COMMIT;
