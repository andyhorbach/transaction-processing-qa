ALTER TABLE idempotency_record
    ADD COLUMN response_snapshot JSONB;

COMMENT ON COLUMN idempotency_record.response_snapshot IS
    'Immutable HTTP 201 response body captured when the idempotency key is first bound; NULL only for legacy pre-migration records.';
