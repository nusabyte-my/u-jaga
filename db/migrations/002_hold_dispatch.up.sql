-- U-Jaga! schema v2. Allow "hold and marshal on site" (docs/CONTRACT.md).
-- When no safe diversion exists the engine lets the operator dispatch marshals right after confirming,
-- with no diversion approval. 001 required approved_at before dispatched_at, so that legal path
-- would be rejected. Dispatch now needs a confirmation; approve still needs one too.
-- Reversible: see 002_hold_dispatch.down.sql.

BEGIN;

ALTER TABLE incidents DROP CONSTRAINT dispatch_needs_approve;
ALTER TABLE incidents ADD CONSTRAINT dispatch_needs_confirm
    CHECK (dispatched_at IS NULL OR confirmed_at IS NOT NULL);

COMMIT;
