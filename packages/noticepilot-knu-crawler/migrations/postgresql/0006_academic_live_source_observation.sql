BEGIN;

CREATE TABLE noticepilot.academic_live_source_capture (
  capture_row_id text PRIMARY KEY,
  capture_id text NOT NULL,
  institution_id text NOT NULL,
  board_id text NOT NULL,
  academic_scope_id text NOT NULL,
  requested_url text NOT NULL,
  effective_url text NOT NULL,
  fetched_at timestamptz NOT NULL,
  http_status integer NOT NULL,
  content_type text,
  etag text,
  last_modified text,
  body_bytes bytea NOT NULL,
  body_length bigint NOT NULL,
  body_sha256 text NOT NULL,
  parser_name text NOT NULL,
  parser_version text NOT NULL,
  item_count integer NOT NULL,
  capture_manifest jsonb NOT NULL,
  capture_fingerprint text NOT NULL,
  created_at timestamptz NOT NULL,

  CONSTRAINT academic_live_source_capture_row_id_format
    CHECK (capture_row_id ~ '^acclivecap_[0-9a-f]{32}$'),
  CONSTRAINT academic_live_source_capture_institution
    CHECK (institution_id = 'kangwon.ac.kr'),
  CONSTRAINT academic_live_source_capture_board
    CHECK (board_id IN ('714', '873')),
  CONSTRAINT academic_live_source_capture_scope_pairing
    CHECK (
      (board_id = '714' AND academic_scope_id = 'chuncheon_samcheok')
      OR (board_id = '873' AND academic_scope_id = 'gangneung_wonju')
    ),
  CONSTRAINT academic_live_source_capture_text_fields
    CHECK (
      length(btrim(capture_id)) > 0
      AND length(btrim(requested_url)) > 0
      AND length(btrim(effective_url)) > 0
      AND length(btrim(parser_name)) > 0
      AND length(btrim(parser_version)) > 0
    ),
  CONSTRAINT academic_live_source_capture_http_status
    CHECK (http_status BETWEEN 200 AND 299),
  CONSTRAINT academic_live_source_capture_body_nonempty
    CHECK (octet_length(body_bytes) > 0),
  CONSTRAINT academic_live_source_capture_body_length
    CHECK (body_length = octet_length(body_bytes)),
  CONSTRAINT academic_live_source_capture_body_sha256
    CHECK (body_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_live_source_capture_item_count
    CHECK (item_count >= 0),
  CONSTRAINT academic_live_source_capture_manifest_object
    CHECK (jsonb_typeof(capture_manifest) = 'object'),
  CONSTRAINT academic_live_source_capture_fingerprint
    CHECK (capture_fingerprint ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_live_source_capture_identity_unique
    UNIQUE (institution_id, board_id, capture_id)
);

CREATE TABLE noticepilot.academic_live_source_capture_item (
  capture_item_id text PRIMARY KEY,
  capture_row_id text NOT NULL REFERENCES noticepilot.academic_live_source_capture(capture_row_id),
  pst_sn text NOT NULL,
  source_url text NOT NULL,
  source_ordinal integer NOT NULL,
  source_record jsonb NOT NULL,
  record_fingerprint text NOT NULL,
  created_at timestamptz NOT NULL,

  CONSTRAINT academic_live_source_capture_item_id_format
    CHECK (capture_item_id ~ '^accliveitem_[0-9a-f]{32}$'),
  CONSTRAINT academic_live_source_capture_item_pst_sn
    CHECK (pst_sn ~ '^[0-9]+$'),
  CONSTRAINT academic_live_source_capture_item_source_url
    CHECK (length(btrim(source_url)) > 0),
  CONSTRAINT academic_live_source_capture_item_ordinal
    CHECK (source_ordinal >= 0),
  CONSTRAINT academic_live_source_capture_item_record_object
    CHECK (jsonb_typeof(source_record) = 'object'),
  CONSTRAINT academic_live_source_capture_item_fingerprint
    CHECK (record_fingerprint ~ '^[0-9a-f]{64}$'),
  CONSTRAINT academic_live_source_capture_item_pst_unique
    UNIQUE (capture_row_id, pst_sn),
  CONSTRAINT academic_live_source_capture_item_ordinal_unique
    UNIQUE (capture_row_id, source_ordinal)
);

CREATE FUNCTION noticepilot.bind_academic_live_source_capture_body_digest()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  NEW.body_length := octet_length(NEW.body_bytes);
  NEW.body_sha256 := encode(sha256(NEW.body_bytes), 'hex');
  RETURN NEW;
END;
$$;

CREATE TRIGGER academic_live_source_capture_bind_body_digest
BEFORE INSERT
ON noticepilot.academic_live_source_capture
FOR EACH ROW
EXECUTE FUNCTION noticepilot.bind_academic_live_source_capture_body_digest();

CREATE FUNCTION noticepilot.reject_academic_live_source_observation_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION USING
    ERRCODE = '55000',
    MESSAGE = 'academic live-source observation is immutable';
END;
$$;

CREATE TRIGGER reject_academic_live_source_capture_update_delete
BEFORE UPDATE OR DELETE
ON noticepilot.academic_live_source_capture
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_academic_live_source_observation_mutation();

CREATE TRIGGER reject_academic_live_source_capture_item_update_delete
BEFORE UPDATE OR DELETE
ON noticepilot.academic_live_source_capture_item
FOR EACH ROW
EXECUTE FUNCTION noticepilot.reject_academic_live_source_observation_mutation();

COMMIT;
