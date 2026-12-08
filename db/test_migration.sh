#!/usr/bin/env bash
# Throwaway Postgres to verify db/migrations. Needs local initdb and pg_ctl. Everything lives in .jebat/pgtest (git-ignored) and is deleted at the end. Run: bash db/test_migration.sh
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
D="$ROOT/.jebat/pgtest"
SOCK="$D/sock"
rm -rf "$D"; mkdir -p "$SOCK"
initdb -D "$D/data" -A trust -U test >"$D/initdb.log" 2>&1 || { echo "initdb failed"; tail -5 "$D/initdb.log"; exit 1; }
{
  echo "listen_addresses = ''"
  echo "unix_socket_directories = '$SOCK'"
  echo "fsync = off"
} >> "$D/data/postgresql.conf"
pg_ctl -D "$D/data" -l "$D/server.log" -w start >/dev/null 2>&1 || { echo "start failed"; tail -10 "$D/server.log"; exit 1; }
P() { psql -X -q -h "$SOCK" -U test -d postgres -v ON_ERROR_STOP=1 "$@"; }
PE() { psql -X -q -h "$SOCK" -U test -d postgres "$@" 2>&1; }   # expect-error variant

echo "== up";   P -f "$ROOT/db/migrations/001_init.up.sql" && echo ok
echo "== tables"; P -At -c "select count(*) from information_schema.tables where table_schema='public'"

ins() { echo "insert into incidents (id,site_id,label,source,state,urgency,score,factors,zone,loc_x,loc_y,brief $1) values ('$2','site-demo-01','SYNTHETIC','sim','$3','high',0.8,'{}','access_zone',43,50,'b' $4)"; }

echo "== valid incident";                     PE -c "$(ins '' INC-1 INCIDENT '')"
echo "== 2nd live incident same site (expect unique violation)"; PE -c "$(ins '' INC-2 INCIDENT '')" | grep -o 'violates unique constraint.*' | head -1
echo "== score 1.5 (expect check violation)";  PE -c "$(ins '' INC-3 CLEARED '')" | head -0; PE -c "update incidents set score=1.5 where id='INC-1'" | grep -o 'violates check constraint.*' | head -1
echo "== approve without confirm (expect violation)"; PE -c "update incidents set approved_at=now() where id='INC-1'" | grep -o 'violates check constraint.*' | head -1
echo "== dispatch without approve (expect violation)"; PE -c "update incidents set confirmed_at=now(), dispatched_at=now() where id='INC-1'" | grep -o 'violates check constraint.*' | head -1
echo "== state CLEARED without closed_at (expect violation)"; PE -c "update incidents set state='CLEARED' where id='INC-1'" | grep -o 'violates check constraint.*' | head -1
echo "== legal path confirm->approve->dispatch->clear"
PE -c "update incidents set confirmed_at=now() where id='INC-1'" ; PE -c "update incidents set approved_at=now() where id='INC-1'"; PE -c "update incidents set dispatched_at=now() where id='INC-1'"; PE -c "update incidents set state='CLEARED', closed_at=now() where id='INC-1'" && echo ok
echo "== new live incident allowed after clear"; PE -c "$(ins '' INC-4 INCIDENT '')" && echo ok
echo "== negative rtt (expect violation)"; PE -c "insert into netprobes (network_label,rtt_ms) values ('Wi-Fi',-3)" | grep -o 'violates check constraint.*' | head -1
echo "== cascade delete"; PE -c "insert into incident_events (incident_id,kind,text) values ('INC-4','alert','x')" ; PE -c "delete from incidents where id='INC-4'"; P -At -c "select count(*) from incident_events"

echo "== down"; P -f "$ROOT/db/migrations/001_init.down.sql" && echo ok
P -At -c "select count(*) from information_schema.tables where table_schema='public'"
echo "== up again (reversible)"; P -f "$ROOT/db/migrations/001_init.up.sql" && echo ok

pg_ctl -D "$D/data" -m fast stop >/dev/null 2>&1
rm -rf "$D"
echo "cleaned up"
