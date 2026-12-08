# U-Jaga! database (optional)

The demo never needs a database. Without `DATABASE_URL` the server keeps incidents, events, evidence pointers, eval results and network probes in memory (`MemoryStore`), which is enough for `/api/history`. PostgreSQL adds persistence across restarts.

## Turn it on
```
docker compose up -d db                       # local dev only; credentials are in docker-compose.yml
export DATABASE_URL=postgresql://ujaga:ujaga@127.0.0.1:5432/ujaga
psql "$DATABASE_URL" -f db/migrations/001_init.up.sql
psql "$DATABASE_URL" -f db/migrations/002_hold_dispatch.up.sql
pip install "psycopg[binary]"                 # the only extra dependency, imported lazily
python3 run.py                                # or: python3 run.py --database-url "$DATABASE_URL"
```
The start-up line says `storage: postgres` or `storage: memory`. If the driver is missing or the database is unreachable the server logs one warning (password masked) and runs in memory. If the database dies later, writes are dropped with a rate-limited warning and `/api/history` answers from memory. Detection and the replay are never blocked.

## Migrations
| File | What |
|---|---|
| `001_init.up/down.sql` | schema v1: sites, incidents, incident_events, evidence, eval_runs, eval_results, netprobes |
| `002_hold_dispatch.up/down.sql` | the engine allows "hold and marshal on site" (dispatch right after confirm when no safe diversion exists). 001 required an approval first and would reject that row. 002 requires only a confirmation. Down backfills `approved_at = dispatched_at` for such rows |

Both directions are exercised by `tests/test_storage.py`. `db/test_migration.sh` still covers 001 only.

## What is stored, and how
- Incident row (state INCIDENT, RESPONSE, CLEARED or DISMISSED), `confirmed_at`, `approved_at`, `dispatched_at`, `closed_at` stamped with the database clock when the operator acts. An incident still open when the engine resets or the server restarts is closed as DISMISSED with a system event "Run ended before the incident was closed".
- Label: `SYNTHETIC` for the simulator. For `video` or `phone` sources it is `STAGED` or `REAL` only if the ingested event carries that `label`; otherwise `SYNTHETIC`.
- Row ids are `<UTC date-time>-<engine id>` (for example `20261208-120746-INC-001`) because the engine restarts at `INC-001` on every run. `GET /api/incident/<id>/events` accepts the stored id, or the engine id (newest run wins).
- Event times: `t_sec` is scenario time. Live sources send epoch seconds, which do not fit `numeric(9,2)`, so those events store NULL there (`at` still has the wall time).
- Evidence rows hold the `/evidence/<file>` pointer and its sha256 when the file exists on disk. No video, plates, faces or per-frame tracks are stored (PRD section 11).
- Network probes without a label are stored as `unlabelled`.

## Read endpoints
- `GET /api/history?limit=20` (1 to 200, newest first) returns `{"store":"memory|postgres","incidents":[...]}`.
- `GET /api/incident/<id>/events` returns `{"incident_id":..., "events":[...]}`, oldest first, or 404.
- `GET /api/eval` returns the last eval (from memory, else the last saved run).

## Implementation notes
- All SQL is in `ujaga/storage/postgres.py` as constants with `%(name)s` parameters. Values are never formatted into SQL.
- Writes go through a bounded queue (1000) to one writer thread. When the queue is full the write is dropped and a warning is logged at most every 30 s.
- Tests run those exact statements on a throwaway local PostgreSQL through `psql` (needs `initdb`, `pg_ctl`, `psql`; skipped otherwise or with `UJAGA_SKIP_PG=1`). The psycopg driver itself is only covered by a fake connection.
