#!/usr/bin/env python3
"""Start the U-Jaga! server. All simulator data is SYNTHETIC."""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ujaga import config as config_mod  # noqa: E402
from ujaga import server  # noqa: E402
from ujaga.storage import open_store  # noqa: E402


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
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        httpd.shutdown()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
