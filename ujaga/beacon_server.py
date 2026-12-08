"""Read-only beacon listener on its own port (docs/LED_ALERT_WORKFLOW.md, "Why a separate read-only port").

An LED cannot authenticate, so this listener can only do four things, all GET:
    /api/beacon   the current beacon command (JSON)
    /beacon       the full-screen page
    /beacon.css   its stylesheet
    /js/beacon.js its script
Everything else is 404, every other method is 405. It has no route into the main API, evidence files, uploads or
video. It sets no CORS header. It receives state through a callable and never touches the engine lock itself.
"""
from __future__ import annotations

import ipaddress
import json
import os
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from . import config as config_mod

DEFAULT_PORT = 8766
MAX_CONNECTIONS = 32
RECV_TIMEOUT_S = 30

# path -> (file under web/, content type). This is the whole allow-list for static content.
ASSETS = {
    "/beacon": ("beacon.html", "text/html; charset=utf-8"),
    "/beacon.css": ("beacon.css", "text/css; charset=utf-8"),
    "/js/beacon.js": (os.path.join("js", "beacon.js"), "text/javascript; charset=utf-8"),
}
API_PATH = "/api/beacon"

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def host_allowed(host_header):
    """Same rule as the main server: the Host header must be an IP address, localhost or a .local name."""
    try:
        host = urlsplit("//" + (host_header or "")).hostname or ""
    except ValueError:
        return False
    if host == "localhost" or host.endswith(".local"):
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def make_handler(get_command, web_dir, recv_timeout_s=RECV_TIMEOUT_S):
    class BeaconHandler(BaseHTTPRequestHandler):
        server_version = "UJagaBeacon/1.0"
        sys_version = ""
        timeout = recv_timeout_s  # per-recv socket timeout: a stalled client cannot hold a thread forever

        def log_message(self, fmt, *args):
            pass

        def _headers(self, ctype, length):
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("Referrer-Policy", "no-referrer")
            # No Access-Control-* header on purpose: other sites cannot read this from a browser.

        def _send(self, status, ctype, data, allow=None):
            self.send_response(status)
            self._headers(ctype, len(data))
            if allow:
                self.send_header("Allow", allow)
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _error(self, status, message, allow=None):
            body = json.dumps({"ok": False, "error": message}, separators=(",", ":")).encode("utf-8")
            self._send(status, "application/json; charset=utf-8", body, allow)

        def _not_allowed(self):
            if not host_allowed(self.headers.get("Host")):
                return self._error(421, "use the server's IP address or localhost in the URL")
            self._error(405, "read-only listener: GET only", allow="GET")

        def __getattr__(self, name):
            # Any HTTP verb (POST, PUT, DELETE, PATCH, OPTIONS, HEAD, TRACE, ...) gets 405, never 501.
            if name.startswith("do_") and name != "do_GET":
                return self._not_allowed
            raise AttributeError(name)

        def do_GET(self):
            try:
                if not host_allowed(self.headers.get("Host")):
                    return self._error(421, "use the server's IP address or localhost in the URL")
                path = urlsplit(self.path).path
                if path == API_PATH:
                    try:
                        body = json.dumps(get_command(), separators=(",", ":")).encode("utf-8")
                    except Exception:  # noqa: BLE001 - the light treats any failure as no answer
                        return self._error(503, "beacon state unavailable")
                    return self._send(200, "application/json; charset=utf-8", body)
                asset = ASSETS.get(path)
                if asset is None:
                    return self._error(404, "not found")
                try:
                    with open(os.path.join(web_dir, asset[0]), "rb") as fh:
                        data = fh.read()
                except OSError:
                    return self._error(404, "not found")
                return self._send(200, asset[1], data)
            except (BrokenPipeError, ConnectionResetError, socket.timeout):
                pass

    return BeaconHandler


class BeaconHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, max_connections=MAX_CONNECTIONS):
        if ":" in str(addr[0]):
            self.address_family = socket.AF_INET6
        self._slots = threading.BoundedSemaphore(max_connections)
        super().__init__(addr, handler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:  # over the cap: refuse quickly instead of queueing threads
                request.settimeout(1.0)
                request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class BeaconHandle:
    """What start_beacon returns: stop it with .shutdown()."""

    def __init__(self, httpd):
        self.httpd = httpd
        self.host, self.port = httpd.server_address[:2]
        self._thread = threading.Thread(target=httpd.serve_forever, daemon=True, name="ujaga-beacon")
        self._thread.start()

    @property
    def server_address(self):
        return self.httpd.server_address

    def shutdown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=2.0)


def create_beacon_server(get_command, host="127.0.0.1", port=DEFAULT_PORT, web_dir=None,
                         max_connections=MAX_CONNECTIONS, recv_timeout_s=RECV_TIMEOUT_S):
    web = os.path.abspath(web_dir or os.path.join(config_mod.REPO_ROOT, "web"))
    return BeaconHTTPServer((host, port), make_handler(get_command, web, recv_timeout_s), max_connections)


def start_beacon(router, host="127.0.0.1", port=DEFAULT_PORT, web_dir=None, **kw):
    """Start the read-only listener in a thread. `router` needs a .command() method.
    Raises OSError if the port is busy (run.py turns that into one warning)."""
    return BeaconHandle(create_beacon_server(router.command, host, port, web_dir, **kw))


if __name__ == "__main__":  # pragma: no cover
    sys.stderr.write("start the beacon with run.py (--beacon-port / --beacon-host)\n")
