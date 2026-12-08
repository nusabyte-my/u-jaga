-- Reverses 001_init.up.sql. Destroys all U-Jaga! data. Back up first: pg_dump "$DATABASE_URL" > backup.sql
BEGIN;
DROP TABLE IF EXISTS netprobes;
DROP TABLE IF EXISTS eval_results;
DROP TABLE IF EXISTS eval_runs;
DROP TABLE IF EXISTS evidence;
DROP TABLE IF EXISTS incident_events;
DROP TABLE IF EXISTS incidents;
DROP TABLE IF EXISTS sites;
COMMIT;
