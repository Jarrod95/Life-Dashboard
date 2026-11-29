"""Exercise callback capture using loopback HTTP and synthetic codes only."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection

import pytest

from app.integrations.withings_client import WithingsError
from app.integrations.withings_oauth import CallbackReceiver


def request(receiver, path):
    connection = HTTPConnection("127.0.0.1", receiver.server.server_port, timeout=3)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def test_callback_ignores_unrelated_requests_and_captures_code(capsys):
    with (CallbackReceiver("http://localhost:0/get_token", "synthetic") as receiver,
          ThreadPoolExecutor() as pool):
        pending = pool.submit(receiver.wait, 5)
        assert request(receiver, "/favicon.ico")[0] == 400
        assert request(receiver, "/get_token?code=private&state=wrong")[0] == 400
        status, body = request(receiver, "/get_token?code=private&state=synthetic")
        assert status == 200
        assert b"private" not in body
        assert pending.result(timeout=3) == (
            "http://localhost:0/get_token?code=private&state=synthetic")
    assert "private" not in str(capsys.readouterr())


def test_callback_denial():
    with (CallbackReceiver("http://localhost:0/get_token", "synthetic") as receiver,
          ThreadPoolExecutor() as pool):
        pending = pool.submit(receiver.wait, 5)
        request(receiver, "/get_token?error=access_denied&state=synthetic")
        with pytest.raises(WithingsError, match="authorization_denied"):
            pending.result(timeout=3)


def test_callback_timeout_releases_port():
    with CallbackReceiver("http://localhost:0/get_token", "synthetic") as receiver:
        port = receiver.server.server_port
        with pytest.raises(WithingsError, match="callback_timeout"):
            receiver.wait(timeout=0)
    with CallbackReceiver(f"http://localhost:{port}/get_token", "synthetic"):
        pass


@pytest.mark.parametrize("uri", ["http://example.com/callback", "https://localhost/callback",
                                "http://0.0.0.0/callback"])
def test_callback_is_loopback_only(uri):
    with pytest.raises(WithingsError, match="loopback_callback_required"):
        CallbackReceiver(uri, "synthetic")


def test_authorize_auto_exchanges_callback_and_binds(monkeypatch):
    from types import SimpleNamespace

    from flask import Flask

    from app import withings_cli
    from app.integrations import withings_oauth

    calls = []
    fake = SimpleNamespace(
        redirect_uri="http://localhost:5000/get_token",
        authorization=lambda: ("https://example.test/consent", "synthetic"),
        authorize_callback=lambda *a, **kw: calls.append((a, kw)))
    monkeypatch.setattr(withings_cli.service, "client", lambda: fake)
    monkeypatch.setattr(withings_cli.service, "bound_account", lambda: None)
    monkeypatch.setattr(withings_cli.service, "bind", lambda c: calls.append(c))
    monkeypatch.setattr(withings_cli.webbrowser, "open", lambda url: calls.append(url))

    class Receiver:
        def __init__(self, uri, state):
            assert (uri, state) == (fake.redirect_uri, "synthetic")
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def wait(self):
            return "synthetic-private-callback"

    monkeypatch.setattr(withings_oauth, "CallbackReceiver", Receiver)
    application = Flask(__name__)
    withings_cli.register(application)
    result = application.test_cli_runner().invoke(args=["withings", "authorize"])
    assert result.exit_code == 0, result.output
    assert calls == ["https://example.test/consent",
                     (("synthetic-private-callback", "synthetic"), {"expected_account": None}),
                     fake]
    assert "synthetic-private-callback" not in result.output
