ALTER TABLE idempotency_record
    ADD COLUMN response_snapshot JSONB;

COMMENT ON COLUMN idempotency_record.response_snapshot IS
    'Immutable HTTP 201 response body captured when creation succeeds; NULL while a claim is in flight and for legacy pre-migration records.';
