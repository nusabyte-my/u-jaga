-- Reverses 002_hold_dispatch.up.sql.
-- Rows dispatched without a diversion approval get approved_at = dispatched_at so the old rule holds.
-- That loses the fact that no diversion was approved. Back up first: pg_dump "$DATABASE_URL" > backup.sql
BEGIN;

UPDATE incidents SET approved_at = dispatched_at WHERE dispatched_at IS NOT NULL AND approved_at IS NULL;
ALTER TABLE incidents DROP CONSTRAINT dispatch_needs_confirm;
ALTER TABLE incidents ADD CONSTRAINT dispatch_needs_approve
    CHECK (dispatched_at IS NULL OR approved_at IS NOT NULL);

COMMIT;
