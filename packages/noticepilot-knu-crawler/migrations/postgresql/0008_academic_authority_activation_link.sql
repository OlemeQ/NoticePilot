BEGIN;

ALTER TABLE noticepilot.academic_live_source_authority_binding
  ADD CONSTRAINT academic_live_source_authority_binding_capture_identity_unique
  UNIQUE (binding_id, capture_item_id);

CREATE TABLE noticepilot.academic_authority_event_identity (
  event_identity_key text PRIMARY KEY,
  institution_id text NOT NULL,
  academic_year integer NOT NULL,
  parent_row_id text NOT NULL
    REFERENCES noticepilot.academic_parent_schedule_row(parent_row_id),
  academic_scope_id text NOT NULL,
  calendar_event_id text NOT NULL UNIQUE,
  identity_payload jsonb NOT NULL,
  identity_fingerprint_sha256 text NOT NULL,
  issued_at timestamptz NOT NULL,

  CONSTRAINT academic_authority_event_identity_key_format
    CHECK (event_identity_key ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_authority_event_identity_institution
    CHECK (institution_id = 'kangwon.ac.kr'),
  CONSTRAINT academic_authority_event_identity_year
    CHECK (academic_year = 2026),
  CONSTRAINT academic_authority_event_identity_scope
    CHECK (academic_scope_id IN ('chuncheon_samcheok', 'gangneung_wonju')),
  CONSTRAINT academic_authority_event_identity_event_id
    CHECK (calendar_event_id ~ '^evt_[0-9a-f]{32}$'),
  CONSTRAINT academic_authority_event_identity_payload
    CHECK (jsonb_typeof(identity_payload) = 'object'),
  CONSTRAINT academic_authority_event_identity_fingerprint
    CHECK (
      identity_fingerprint_sha256 ~ '^[0-9a-f]{64}$'
      AND event_identity_key = identity_fingerprint_sha256
    ),
  CONSTRAINT academic_authority_event_identity_natural_unique
    UNIQUE (institution_id, academic_year, parent_row_id, academic_scope_id),
  CONSTRAINT academic_authority_event_identity_pair_unique
    UNIQUE (event_identity_key, calendar_event_id),
  CONSTRAINT academic_authority_event_identity_payload_relationship
    CHECK (
      identity_payload = jsonb_build_object(
        'academicScopeId', academic_scope_id,
        'academicYear', academic_year,
        'institutionId', institution_id,
        'parentRowId', parent_row_id
      )
    )
);

CREATE TABLE noticepilot.academic_authority_source_link (
  source_link_id text PRIMARY KEY,
  binding_id text NOT NULL UNIQUE
    REFERENCES noticepilot.academic_live_source_authority_binding(binding_id),
  event_identity_key text NOT NULL
    REFERENCES noticepilot.academic_authority_event_identity(event_identity_key),
  calendar_event_id text NOT NULL
    REFERENCES noticepilot.academic_authority_event_identity(calendar_event_id),
  capture_item_id text NOT NULL
    REFERENCES noticepilot.academic_live_source_capture_item(capture_item_id),
  source_identity_key text NOT NULL,
  observed_source_url text NOT NULL,
  representative_url text NOT NULL,
  source_publication_status text NOT NULL,
  evidence jsonb NOT NULL,
  link_fingerprint_sha256 text NOT NULL,
  recorded_at timestamptz NOT NULL,

  CONSTRAINT academic_authority_source_link_id_format
    CHECK (source_link_id ~ '^evsrc_[0-9a-f]{32}$'),
  CONSTRAINT academic_authority_source_link_source_identity
    CHECK (source_identity_key ~ '^kangwon[.]ac[.]kr:(714|873):[0-9]+$'),
  CONSTRAINT academic_authority_source_link_urls
    CHECK (
      observed_source_url ~ '^https://www[.]kangwon[.]ac[.]kr/ko/bbs/(714|873)/(detail|list)[.]do'
      AND representative_url ~ '^https://www[.]kangwon[.]ac[.]kr/ko/bbs/(714|873)/(detail|list)[.]do'
    ),
  CONSTRAINT academic_authority_source_link_publication
    CHECK (source_publication_status IN (
      'published_official_url', 'published_safe_list_fallback'
    )),
  CONSTRAINT academic_authority_source_link_evidence
    CHECK (jsonb_typeof(evidence) = 'object'),
  CONSTRAINT academic_authority_source_link_fingerprint
    CHECK (link_fingerprint_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_authority_source_link_binding_capture_fk
    FOREIGN KEY (binding_id, capture_item_id)
    REFERENCES noticepilot.academic_live_source_authority_binding(
      binding_id, capture_item_id
    ),
  CONSTRAINT academic_authority_source_link_identity_pair_fk
    FOREIGN KEY (event_identity_key, calendar_event_id)
    REFERENCES noticepilot.academic_authority_event_identity(
      event_identity_key, calendar_event_id
    ),
  CONSTRAINT academic_authority_source_link_provenance_unique
    UNIQUE (
      source_link_id, binding_id, event_identity_key, calendar_event_id
    )
);

CREATE TABLE noticepilot.academic_authority_activation_receipt (
  receipt_id text PRIMARY KEY,
  binding_id text NOT NULL UNIQUE
    REFERENCES noticepilot.academic_live_source_authority_binding(binding_id),
  event_identity_key text NOT NULL,
  calendar_event_id text NOT NULL,
  source_link_id text NOT NULL,
  active_revision_id text NOT NULL,
  head_generation bigint NOT NULL,
  activation_status text NOT NULL,
  projection_fingerprint_sha256 text NOT NULL,
  receipt_payload jsonb NOT NULL,
  receipt_fingerprint_sha256 text NOT NULL,
  recorded_at timestamptz NOT NULL,

  CONSTRAINT academic_authority_activation_receipt_id_format
    CHECK (receipt_id ~ '^acadactrcpt_[0-9a-f]{32}$'),
  CONSTRAINT academic_authority_activation_receipt_revision_id
    CHECK (active_revision_id ~ '^evrev_[0-9a-f]{32}$'),
  CONSTRAINT academic_authority_activation_receipt_generation
    CHECK (head_generation >= 1),
  CONSTRAINT academic_authority_activation_receipt_status
    CHECK (activation_status IN ('created', 'activated', 'reused')),
  CONSTRAINT academic_authority_activation_receipt_projection_fingerprint
    CHECK (projection_fingerprint_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_authority_activation_receipt_payload
    CHECK (
      jsonb_typeof(receipt_payload) = 'object'
      AND receipt_payload = jsonb_build_object(
        'activationStatus', activation_status,
        'activeRevisionId', active_revision_id,
        'bindingId', binding_id,
        'calendarEventId', calendar_event_id,
        'eventIdentityKey', event_identity_key,
        'headGeneration', head_generation,
        'projectionFingerprintSha256', projection_fingerprint_sha256,
        'sourceLinkId', source_link_id
      )
    ),
  CONSTRAINT academic_authority_activation_receipt_fingerprint
    CHECK (receipt_fingerprint_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_authority_activation_receipt_source_link_fk
    FOREIGN KEY (
      source_link_id, binding_id, event_identity_key, calendar_event_id
    )
    REFERENCES noticepilot.academic_authority_source_link(
      source_link_id, binding_id, event_identity_key, calendar_event_id
    ),
  CONSTRAINT academic_authority_activation_receipt_active_revision_fk
    FOREIGN KEY (calendar_event_id, active_revision_id)
    REFERENCES noticepilot.academic_calendar_event_activation(
      calendar_event_id, revision_id
    )
);

CREATE FUNCTION noticepilot.reject_academic_authority_activation_provenance_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION USING
    ERRCODE = '55000',
    MESSAGE = 'academic authority activation provenance is immutable';
END;
$$;

CREATE TRIGGER reject_academic_authority_event_identity_update_delete
BEFORE UPDATE OR DELETE ON noticepilot.academic_authority_event_identity
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_academic_authority_activation_provenance_mutation();

CREATE TRIGGER reject_academic_authority_source_link_update_delete
BEFORE UPDATE OR DELETE ON noticepilot.academic_authority_source_link
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_academic_authority_activation_provenance_mutation();

CREATE TRIGGER reject_academic_authority_activation_receipt_update_delete
BEFORE UPDATE OR DELETE ON noticepilot.academic_authority_activation_receipt
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_academic_authority_activation_provenance_mutation();

COMMIT;
