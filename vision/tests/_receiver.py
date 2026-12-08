"""A tiny stand-in for POST /api/ingest, on an ephemeral port, for tests."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Receiver:
    def __init__(self, fail_first=0, fail_status=503, reject_with=None, ping_clock=None, ping_status=200):
        """fail_first: answer that many requests with fail_status, then accept.
        reject_with: always answer this status (e.g. 400).
        ping_clock: callable returning the fake server epoch seconds for GET /api/netprobe/ping
        (None: the route answers 404). ping_status: status for the ping (e.g. 500)."""
        self.requests = []   # list of (path, parsed body)
        self.events = []
        self.fail_first = fail_first
        self.fail_status = fail_status
        self.reject_with = reject_with
        self.ping_clock = ping_clock
        self.ping_status = ping_status
        self.pings = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                pass

            def do_GET(self):
                if self.path.split("?")[0] == "/api/netprobe/ping" and outer.ping_clock is not None:
                    outer.pings += 1
                    status = outer.ping_status
                    data = json.dumps({"ts": outer.ping_clock()} if status == 200 else {"error": "x"}).encode()
                else:
                    status, data = 404, b'{"error":"not found"}'
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                status = 200
                if outer.reject_with:
                    status = outer.reject_with
                elif outer.fail_first > 0:
                    outer.fail_first -= 1
                    status = outer.fail_status
                body = {"ok": status == 200}
                if status == 200:
                    parsed = json.loads(raw)
                    batch = parsed if isinstance(parsed, list) else [parsed]
                    outer.requests.append((self.path, self.headers.get("Content-Type"), batch))
                    outer.events.extend(batch)
                    body["accepted"] = len(batch)
                else:
                    body["error"] = "test failure"
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def closed_port_url():
    """URL of a localhost port nothing listens on."""
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"
