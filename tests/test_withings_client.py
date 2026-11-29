from contextlib import nullcontext
import pytest
from app.integrations.withings_client import Client, WithingsError


class Store:
    lock = nullcontext()
    value = {"access_token": "old", "refresh_token": "old-refresh",
             "userid": "synthetic", "expires_at": 1000}

    def load(self):
        return self.value

    def save(self, value):
        self.value = value


class Response:
    def __init__(self, body, code=200):
        self.body, self.status_code, self.headers = body, code, {}

    def json(self):
        return self.body


class Session:
    def __init__(self, responses):
        self.responses, self.calls = iter(responses), []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        return next(self.responses)


def ok(body):
    return Response({"status": 0, "body": body})


def client(responses):
    return Client("id", "secret", "http://localhost/callback", Store(),
                  Session(responses), clock=lambda: 0, sleep=lambda _: None)


def test_refresh_and_rotation():
    c = client([Response({}, 401), ok({"access_token": "new", "refresh_token": "rotated",
                  "userid": "synthetic", "expires_in": 10800}), ok({"activities": []})])
    assert list(c.pages("/v2/measure", "getactivity")) == [{"activities": []}]
    assert c.store.value["refresh_token"] == "rotated"
    assert c.session.calls[-1][1]["headers"]["Authorization"] == "Bearer new"


def test_repeated_cursor():
    c = client([ok({"more": 1, "offset": 1}), ok({"more": 1, "offset": 1})])
    with pytest.raises(WithingsError, match="invalid_pagination"):
        list(c.pages("/v2/measure", "getactivity"))


def test_callback_state_and_path():
    c = client([])
    with pytest.raises(WithingsError, match="authorization_failed"):
        c.authorize_callback("http://localhost/callback?code=x&state=bad", "good")
    with pytest.raises(WithingsError, match="redirect_mismatch"):
        c.authorize_callback("http://localhost/other?code=x&state=good", "good")


def test_invalid_grant():
    c = client([Response({}, 401), Response({"error": "invalid_grant"}, 400)])
    with pytest.raises(WithingsError, match="reauthorization_required"):
        list(c.pages("/v2/measure", "getactivity"))


def test_retry():
    c = client([Response({}, 429), ok({"activities": []})])
    assert list(c.pages("/v2/measure", "getactivity")) == [{"activities": []}]
