#!/usr/bin/env python3
"""Start the U-Jaga! server. All simulator data is SYNTHETIC."""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ujaga import alerts, beacon_server  # noqa: E402
from ujaga import config as config_mod  # noqa: E402
from ujaga import server  # noqa: E402
from ujaga.storage import open_store  # noqa: E402


def start_alerts(httpd, args):
    """Alert router (always, for the console strip) and the read-only beacon listener (unless port 0)."""
    hook = os.environ.get("UJAGA_ALERT_WEBHOOK") or None
    try:
        router = alerts.AlertRouter(httpd.app.engine.snapshot, alerts.load_policy(), webhook_url=hook)
    except (OSError, ValueError) as e:
        print("warning: alert router disabled (%s); the beacon is not available" % e, file=sys.stderr)
        return None, None
    router.start()
    httpd.app.alerts = router
    if hook:
        from urllib.parse import urlsplit
        u = urlsplit(hook)
        print("alert webhook: ON (beacon commands only) -> %s://%s (path not shown)" % (u.scheme, u.netloc.split("@")[-1]))
    if not args.beacon_port:
        print("beacon listener: disabled (--beacon-port 0); the console still serves /api/beacon")
        return router, None
    try:
        beacon = beacon_server.start_beacon(router, args.beacon_host, args.beacon_port)
    except OSError as e:
        print("warning: beacon listener not started, %s:%d unavailable (%s). Continuing without it."
              % (args.beacon_host, args.beacon_port, e.strerror or e), file=sys.stderr)
        return router, None
    bh, bp = beacon.server_address[:2]
    print("beacon (read-only): http://%s:%d/beacon  and  http://%s:%d/api/beacon  (console: /api/beacon on the main port)"
          % (bh, bp, bh, bp))
    if bh not in ("127.0.0.1", "::1", "localhost"):
        print("  note: the beacon listener is reachable from other machines. It only shows state, but use a trusted "
              "network. Point the ESP32 at this machine's LAN IP, not %s" % bh)
    return router, beacon


def main(argv=None):
    ap = argparse.ArgumentParser(description="U-Jaga! incident detection console (stdlib only)")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-sim", action="store_true",
                    help="do not start any scenario; wait for /api/scenario/start or /api/ingest")
    ap.add_argument("--scenario", default=None, help="scenario to replay at launch (default S1_normal_flow, the baseline; unless --no-sim)")
    ap.add_argument("--config", default=config_mod.DEFAULT_PATH, help="path to scenarios.json")
    ap.add_argument("--database-url", default=os.environ.get("DATABASE_URL"),
                    help="optional PostgreSQL URL for persistence (default: env DATABASE_URL). "
                         "Unset or unreachable means in-memory only; the demo never needs it")
    ap.add_argument("--beacon-port", type=int, default=beacon_server.DEFAULT_PORT,
                    help="read-only beacon listener port for the LED / full-screen page (default 8766, 0 disables)")
    ap.add_argument("--beacon-host", default="127.0.0.1",
                    help="beacon bind address (default 127.0.0.1; use 0.0.0.0 only on a network you trust)")
    ap.add_argument("--verbose", action="store_true", help="log every HTTP request")
    args = ap.parse_args(argv)

    cfg = config_mod.load(args.config)
    store = open_store(args.database_url or None)
    httpd = server.create_server(args.host, args.port, cfg, store=store)
    if args.verbose:
        httpd.RequestHandlerClass.quiet = False
    if not args.no_sim:
        sc = cfg.scenario(args.scenario or "S1_normal_flow")
        if sc is None:
            print("unknown scenario %s" % args.scenario, file=sys.stderr)
            return 2
        httpd.app.runner.start(sc)
    host, port = httpd.server_address[:2]
    print("U-Jaga! listening on http://%s:%d  (all simulator data is SYNTHETIC; storage: %s)"
          % (host, port, store.kind))
    router, beacon = start_alerts(httpd, args)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        if beacon is not None:
            beacon.shutdown()
        if router is not None:
            router.stop()
        httpd.shutdown()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
