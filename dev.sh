#!/usr/bin/env bash
# U-Jaga! local dev. Run from the repo root in your own terminal.
#   ./dev.sh                start backend + console on http://127.0.0.1:8765 (replays S1 at launch)
#   ./dev.sh idle           same, but start with no scenario running
#   ./dev.sh s2             start on the stalled-vehicle scenario
#   ./dev.sh lan            listen on 0.0.0.0 so a phone on the same Wi-Fi/5G hotspot can open /phone
#   ./dev.sh mock           console against the Node mock server on http://127.0.0.1:8767 (no Python needed)
#   ./dev.sh test           run all tests (core + vision) and the end-to-end check (tools/e2e.py)
#   ./dev.sh db             start local Postgres with docker compose and print DATABASE_URL (optional)
# One process serves both the API and the web console. Stop with Ctrl+C.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
PORT="${PORT:-8765}"
cmd="${1:-run}"

case "$cmd" in
  run)
    echo "U-Jaga! console:  http://127.0.0.1:$PORT   marshal: /marshal   phone probe: /phone"
    exec python3 run.py --port "$PORT"
    ;;
  idle)
    echo "U-Jaga! console (idle):  http://127.0.0.1:$PORT"
    exec python3 run.py --port "$PORT" --no-sim
    ;;
  s2)
    echo "U-Jaga! console (S2 stalled vehicle):  http://127.0.0.1:$PORT"
    exec python3 run.py --port "$PORT" --scenario S2_stalled_vehicle
    ;;
  lan)
    ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
    echo "On this laptop:  http://127.0.0.1:$PORT"
    echo "On a phone on the same network:  http://${ip:-<laptop-ip>}:$PORT/phone"
    echo "Only do this on a network you trust. There is no login."
    exec python3 run.py --port "$PORT" --host 0.0.0.0 --no-sim
    ;;
  mock)
    echo "Mock console:  http://127.0.0.1:8767   (try /?scenario=S2&speed=5)"
    exec node web/dev/mock-server.mjs 8767
    ;;
  test)
    python3 -m unittest discover -s tests
    python3 -m unittest discover -s vision/tests
    python3 tools/e2e.py
    ;;
  db)
    docker compose up -d db
    echo "Run once:  psql postgresql://ujaga:ujaga@127.0.0.1:5432/ujaga -f db/migrations/001_init.up.sql -f db/migrations/002_hold_dispatch.up.sql"
    echo "Then:      DATABASE_URL=postgresql://ujaga:ujaga@127.0.0.1:5432/ujaga ./dev.sh"
    echo "Needs:     pip install \"psycopg[binary]\"  (without it the server falls back to memory and says so)"
    ;;
  *)
    sed -n '2,10p' "$0"; exit 2
    ;;
esac
