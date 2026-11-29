"""Temporary loopback-only OAuth callback receiver; never logs callback secrets."""
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from app.integrations.withings_client import WithingsError


class CallbackReceiver:
    def __init__(self, redirect_uri, state):
        target = urlsplit(redirect_uri)
        if (target.scheme != "http" or target.hostname not in ("localhost", "127.0.0.1")
                or target.username or target.password or target.fragment):
            raise WithingsError("loopback_callback_required_use_manual")
        self.callback = None
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(2)
                super().setup()

            def log_message(self, *_args):
                pass

            def do_GET(self):
                actual = urlsplit(self.path)
                query = parse_qs(actual.query)
                valid = (actual.path == (target.path or "/")
                         and len(query.get("state", [])) == 1
                         and hmac.compare_digest(query["state"][0].encode(), state.encode())
                         and (len(query.get("code", [])) == 1 or "error" in query))
                if valid:
                    receiver.callback = redirect_uri.split("?", 1)[0] + "?" + actual.query
                body = (b"Callback received. Return to the authorization terminal for the result."
                        if valid else b"Invalid callback. Continue authorization in Withings.")
                self.send_response(200 if valid else 400)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(body)

        try:
            port = target.port if target.port is not None else 80
            self.server = HTTPServer(("127.0.0.1", port), Handler)
        except OSError:
            raise WithingsError("callback_port_unavailable_use_manual") from None
        self.server.timeout = 1

    def wait(self, timeout=300):
        deadline = monotonic() + timeout
        while self.callback is None and monotonic() < deadline:
            self.server.handle_request()
        if self.callback is None:
            raise WithingsError("callback_timeout_run_authorize_again")
        if "error" in parse_qs(urlsplit(self.callback).query):
            raise WithingsError("authorization_denied")
        return self.callback

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.server.server_close()
