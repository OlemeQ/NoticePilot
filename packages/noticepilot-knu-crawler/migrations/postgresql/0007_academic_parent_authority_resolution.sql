BEGIN;

CREATE TABLE noticepilot.academic_parent_document (
  parent_document_id text PRIMARY KEY,
  institution_id text NOT NULL,
  academic_year integer NOT NULL,
  title text NOT NULL,
  article_no text NOT NULL,
  attach_no text NOT NULL,
  official_download_url text NOT NULL,
  document_sha256 text NOT NULL,
  contains_next_calendar_year_continuation boolean NOT NULL,
  document_payload jsonb NOT NULL,
  document_fingerprint_sha256 text NOT NULL,
  recorded_at timestamptz NOT NULL,

  CONSTRAINT academic_parent_document_id_format
    CHECK (parent_document_id ~ '^[a-z0-9][a-z0-9-]{2,127}$'),
  CONSTRAINT academic_parent_document_institution
    CHECK (institution_id = 'kangwon.ac.kr'),
  CONSTRAINT academic_parent_document_year
    CHECK (academic_year BETWEEN 2000 AND 2100),
  CONSTRAINT academic_parent_document_text_fields
    CHECK (
      length(btrim(title)) BETWEEN 1 AND 500
      AND article_no ~ '^[0-9]+$'
      AND attach_no ~ '^[0-9]+$'
      AND length(btrim(official_download_url)) BETWEEN 1 AND 2000
      AND official_download_url ~ '^https://german[.]kangwon[.]ac[.]kr/'
    ),
  CONSTRAINT academic_parent_document_sha256
    CHECK (document_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_parent_document_payload_object
    CHECK (jsonb_typeof(document_payload) = 'object'),
  CONSTRAINT academic_parent_document_fingerprint
    CHECK (document_fingerprint_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_parent_document_year_unique
    UNIQUE (institution_id, academic_year),
  CONSTRAINT academic_parent_document_identity_year_unique
    UNIQUE (parent_document_id, academic_year)
);

CREATE TABLE noticepilot.academic_parent_schedule_row (
  parent_row_id text PRIMARY KEY,
  parent_document_id text NOT NULL
    REFERENCES noticepilot.academic_parent_document(parent_document_id),
  source_ordinal integer NOT NULL,
  source_text text NOT NULL,
  normalized_title text NOT NULL,
  normalized_start date NOT NULL,
  normalized_end date NOT NULL,
  semantic_event_code text NOT NULL,
  academic_phase text NOT NULL,
  term_evidence jsonb NOT NULL,
  scope_evidence text NOT NULL,
  warning_codes jsonb NOT NULL,
  row_payload jsonb NOT NULL,
  row_fingerprint_sha256 text NOT NULL,
  recorded_at timestamptz NOT NULL,

  CONSTRAINT academic_parent_schedule_row_id_format
    CHECK (parent_row_id ~ '^acadparentrow_[0-9a-f]{32}$'),
  CONSTRAINT academic_parent_schedule_row_ordinal
    CHECK (source_ordinal >= 0),
  CONSTRAINT academic_parent_schedule_row_text_fields
    CHECK (
      length(btrim(source_text)) BETWEEN 1 AND 500
      AND length(btrim(normalized_title)) BETWEEN 1 AND 500
      AND length(btrim(semantic_event_code)) BETWEEN 1 AND 120
      AND academic_phase IN ('spring', 'summer', 'fall', 'winter')
    ),
  CONSTRAINT academic_parent_schedule_row_date_range
    CHECK (normalized_end >= normalized_start),
  CONSTRAINT academic_parent_schedule_row_term_evidence_array
    CHECK (jsonb_typeof(term_evidence) = 'array' AND jsonb_array_length(term_evidence) > 0),
  CONSTRAINT academic_parent_schedule_row_scope
    CHECK (scope_evidence = 'parent_document_global'),
  CONSTRAINT academic_parent_schedule_row_warning_codes_array
    CHECK (jsonb_typeof(warning_codes) = 'array'),
  CONSTRAINT academic_parent_schedule_row_payload_object
    CHECK (jsonb_typeof(row_payload) = 'object'),
  CONSTRAINT academic_parent_schedule_row_fingerprint
    CHECK (row_fingerprint_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_parent_schedule_row_ordinal_unique
    UNIQUE (parent_document_id, source_ordinal),
  CONSTRAINT academic_parent_schedule_row_document_identity_unique
    UNIQUE (parent_document_id, parent_row_id)
);

CREATE TABLE noticepilot.academic_live_source_authority_binding (
  binding_id text PRIMARY KEY,
  capture_item_id text NOT NULL
    REFERENCES noticepilot.academic_live_source_capture_item(capture_item_id),
  parent_document_id text NOT NULL
    REFERENCES noticepilot.academic_parent_document(parent_document_id),
  parent_row_id text,
  resolution_status text NOT NULL,
  academic_year integer,
  academic_scope_id text NOT NULL,
  primary_term text,
  occurrence_term text,
  occurrence_season text,
  term_memberships jsonb NOT NULL,
  subscription_bundle text,
  operational_title text,
  operational_start date,
  operational_end date,
  resolution_review_state text NOT NULL,
  auto_activation_eligible boolean NOT NULL,
  source_publication_status text NOT NULL,
  representative_url text,
  matching_policy_version text NOT NULL,
  term_policy_version text NOT NULL,
  warning_codes jsonb NOT NULL,
  evidence jsonb NOT NULL,
  binding_fingerprint_sha256 text NOT NULL,
  recorded_at timestamptz NOT NULL,

  CONSTRAINT academic_live_source_authority_binding_id_format
    CHECK (binding_id ~ '^acadauthbind_[0-9a-f]{32}$'),
  CONSTRAINT academic_live_source_authority_binding_parent_row
    FOREIGN KEY (parent_document_id, parent_row_id)
    REFERENCES noticepilot.academic_parent_schedule_row(parent_document_id, parent_row_id),
  CONSTRAINT academic_live_source_authority_binding_parent_year
    FOREIGN KEY (parent_document_id, academic_year)
    REFERENCES noticepilot.academic_parent_document(parent_document_id, academic_year),
  CONSTRAINT academic_live_source_authority_binding_status
    CHECK (resolution_status IN (
      'exact_match',
      'strict_extension_match',
      'live_correction_match',
      'unresolved',
      'ambiguous',
      'scope_conflict',
      'semantic_conflict',
      'insufficient_bundle_evidence'
    )),
  CONSTRAINT academic_live_source_authority_binding_parent_membership
    CHECK (
      (parent_row_id IS NULL AND academic_year IS NULL)
      OR (parent_row_id IS NOT NULL AND academic_year BETWEEN 2000 AND 2100)
    ),
  CONSTRAINT academic_live_source_authority_binding_scope
    CHECK (academic_scope_id IN ('chuncheon_samcheok', 'gangneung_wonju')),
  CONSTRAINT academic_live_source_authority_binding_primary_term
    CHECK (primary_term IS NULL OR primary_term IN ('spring', 'summer', 'fall', 'winter')),
  CONSTRAINT academic_live_source_authority_binding_occurrence_term
    CHECK (occurrence_term IS NULL OR occurrence_term IN ('spring', 'summer', 'fall', 'winter')),
  CONSTRAINT academic_live_source_authority_binding_occurrence_season
    CHECK (occurrence_season IS NULL OR occurrence_season IN ('spring', 'summer', 'fall', 'winter')),
  CONSTRAINT academic_live_source_authority_binding_term_memberships
    CHECK (jsonb_typeof(term_memberships) = 'array'),
  CONSTRAINT academic_live_source_authority_binding_bundle
    CHECK (subscription_bundle IS NULL OR subscription_bundle IN ('spring_summer', 'fall_winter', 'both')),
  CONSTRAINT academic_live_source_authority_binding_term_bundle_completeness
    CHECK (
      (
        primary_term IS NULL
        AND subscription_bundle IS NULL
        AND jsonb_array_length(term_memberships) = 0
      )
      OR (
        primary_term IS NOT NULL
        AND subscription_bundle IS NOT NULL
        AND jsonb_array_length(term_memberships) > 0
      )
    ),
  CONSTRAINT academic_live_source_authority_binding_operational_text
    CHECK (operational_title IS NULL OR length(btrim(operational_title)) BETWEEN 1 AND 500),
  CONSTRAINT academic_live_source_authority_binding_operational_dates
    CHECK (
      operational_start IS NULL
      OR operational_end IS NULL
      OR (
        operational_start IS NOT NULL
        AND operational_end IS NOT NULL
        AND operational_end >= operational_start
      )
    ),
  CONSTRAINT academic_live_source_authority_binding_review_state
    CHECK (resolution_review_state IN ('auto_confirmed', 'requires_review')),
  CONSTRAINT academic_live_source_authority_binding_publication
    CHECK (source_publication_status IN (
      'published_official_url',
      'published_safe_list_fallback',
      'withheld',
      'absent'
    )),
  CONSTRAINT academic_live_source_authority_binding_representative_url
    CHECK (
      (
        source_publication_status IN ('published_official_url', 'published_safe_list_fallback')
        AND representative_url ~ '^https://www[.]kangwon[.]ac[.]kr/ko/bbs/(714|873)/(detail|list)[.]do'
      )
      OR (
        source_publication_status IN ('withheld', 'absent')
        AND representative_url IS NULL
      )
    ),
  CONSTRAINT academic_live_source_authority_binding_policy_versions
    CHECK (
      length(btrim(matching_policy_version)) BETWEEN 1 AND 120
      AND length(btrim(term_policy_version)) BETWEEN 1 AND 120
    ),
  CONSTRAINT academic_live_source_authority_binding_warning_codes
    CHECK (jsonb_typeof(warning_codes) = 'array'),
  CONSTRAINT academic_live_source_authority_binding_evidence
    CHECK (jsonb_typeof(evidence) = 'object'),
  CONSTRAINT academic_live_source_authority_binding_fingerprint
    CHECK (binding_fingerprint_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_live_source_authority_binding_auto_approval
    CHECK (
      NOT auto_activation_eligible
      OR (
        resolution_status IN ('exact_match', 'strict_extension_match')
        AND parent_row_id IS NOT NULL
        AND academic_year IS NOT NULL
        AND primary_term IS NOT NULL
        AND subscription_bundle IS NOT NULL
        AND jsonb_array_length(term_memberships) > 0
        AND operational_title IS NOT NULL
        AND operational_start IS NOT NULL
        AND operational_end IS NOT NULL
        AND resolution_review_state = 'auto_confirmed'
        AND source_publication_status IN ('published_official_url', 'published_safe_list_fallback')
      )
    ),
  CONSTRAINT academic_live_source_authority_binding_review_only
    CHECK (
      auto_activation_eligible
      OR (
        resolution_review_state = 'requires_review'
        AND (
          resolution_status NOT IN ('exact_match', 'strict_extension_match')
          OR source_publication_status IN ('withheld', 'absent')
        )
      )
    ),
  CONSTRAINT academic_live_source_authority_binding_identity_unique
    UNIQUE (capture_item_id, parent_document_id, matching_policy_version, term_policy_version)
);

CREATE FUNCTION noticepilot.reject_academic_parent_authority_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION USING
    ERRCODE = '55000',
    MESSAGE = 'academic parent authority is immutable';
END;
$$;

CREATE TRIGGER reject_academic_parent_document_update_delete
BEFORE UPDATE OR DELETE
ON noticepilot.academic_parent_document
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_academic_parent_authority_mutation();

CREATE TRIGGER reject_academic_parent_schedule_row_update_delete
BEFORE UPDATE OR DELETE
ON noticepilot.academic_parent_schedule_row
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_academic_parent_authority_mutation();

CREATE TRIGGER reject_academic_live_source_authority_binding_update_delete
BEFORE UPDATE OR DELETE
ON noticepilot.academic_live_source_authority_binding
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_academic_parent_authority_mutation();

COMMIT;
