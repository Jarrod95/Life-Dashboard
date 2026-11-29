"""Read-only Withings transport. Token storage is injected for isolated tests."""
import hmac
import json
import os
import random
from pathlib import Path
import secrets
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from filelock import FileLock
import requests

BASE = "https://wbsapi.withings.net"
AUTH = "https://account.withings.com/oauth2_user/authorize2"
AUTH_FAILURE = {100, 101, 102, 200, 401}
PERMISSION = {214, 277, 2553, 2555}
ACTIONS = {
    ("/v2/measure", "getactivity"), ("/v2/measure", "getworkouts"),
    ("/v2/measure", "getintradayactivity"), ("/v2/sleep", "getsummary"),
    ("/v2/sleep", "get"), ("/measure", "getmeas"), ("/v2/user", "getdevice"),
}


class WithingsError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class DPAPIStore:
    """Current Windows user only. No plaintext fallback."""
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = FileLock(str(self.path) + ".lock", timeout=60)

    def load(self):
        if not self.path.exists():
            return None
        try:
            import win32crypt
            return json.loads(win32crypt.CryptUnprotectData(
                self.path.read_bytes(), None, None, None, 0)[1])
        except Exception:
            raise WithingsError("secure_cache_unavailable") from None

    def save(self, value):
        if os.name != "nt":
            raise WithingsError("windows_secure_cache_required")
        tmp = self.path.with_name(self.path.name + ".pending")
        try:
            import win32crypt
            encrypted = win32crypt.CryptProtectData(
                json.dumps(value).encode(), None, None, None, None, 0)
            with tmp.open("wb") as file:
                file.write(encrypted)
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp, self.path)
        except Exception:
            raise WithingsError("secure_cache_write_failed") from None
        finally:
            tmp.unlink(missing_ok=True)


class Client:
    def __init__(self, client_id, secret, redirect_uri, store, session=None,
                 clock=time.time, sleep=time.sleep):
        self.client_id, self.secret, self.redirect_uri = client_id, secret, redirect_uri
        self.store = store
        self.session = session or requests.Session()
        self.clock, self.sleep = clock, sleep
        if not all((client_id, secret, redirect_uri)):
            raise WithingsError("not_configured")

    def authorization(self):
        state = secrets.token_urlsafe(32)
        url = AUTH + "?" + urlencode({
            "response_type": "code", "client_id": self.client_id,
            "scope": "user.info,user.metrics,user.activity",
            "redirect_uri": self.redirect_uri, "state": state})
        return url, state

    def authorize_callback(self, callback, state, expected_account=None):
        expected, actual = urlsplit(self.redirect_uri), urlsplit(callback)
        if (expected.scheme, expected.netloc, expected.path) != (
                actual.scheme, actual.netloc, actual.path):
            raise WithingsError("redirect_mismatch")
        query = parse_qs(actual.query)
        if (len(query.get("state", [])) != 1
                or not hmac.compare_digest(query["state"][0], state)
                or len(query.get("code", [])) != 1):
            raise WithingsError("authorization_failed")
        with self.store.lock:
            return self._exchange(expected_account=expected_account, grant_type="authorization_code",
                                  code=query["code"][0], redirect_uri=self.redirect_uri)["userid"]

    def _exchange(self, expected_account=None, **grant):
        try:
            response = self.session.post(BASE + "/v2/oauth2", data={
                "action": "requesttoken", "client_id": self.client_id,
                "client_secret": self.secret, **grant}, timeout=30, allow_redirects=False)
            if response.status_code == 429 or response.status_code >= 500:
                raise WithingsError("token_endpoint_unavailable")
            data = response.json()
        except (requests.RequestException, ValueError):
            raise WithingsError("token_exchange_uncertain") from None
        if not isinstance(data, dict):
            raise WithingsError("invalid_token_response")
        if data.get("error") == "invalid_grant" or data.get("status") in AUTH_FAILURE:
            raise WithingsError("reauthorization_required")
        if response.status_code != 200 or data.get("status") != 0:
            raise WithingsError("token_exchange_failed")
        token = data.get("body")
        if not isinstance(token, dict):
            raise WithingsError("invalid_token_response")
        try:
            value = {"access_token": token["access_token"], "refresh_token": token["refresh_token"],
                     "userid": str(token["userid"]),
                     "expires_at": self.clock() + int(token["expires_in"])}
            if not all(isinstance(value[k], str) and value[k] for k in ("access_token", "refresh_token", "userid")):
                raise ValueError()
        except (KeyError, ValueError, TypeError):
            raise WithingsError("invalid_token_response") from None
        if expected_account is not None:
            from hashlib import sha256
            account = sha256(json.dumps(value['userid'], separators=(',', ':')).encode()).hexdigest()
            if account != expected_account:
                raise WithingsError('account_mismatch')
        self.store.save(value)
        return value

    def token(self, rejected=None):
        with self.store.lock:
            token = self.store.load()
            if not token:
                raise WithingsError("reauthorization_required")
            if (token["expires_at"] <= self.clock() + 60
                    or rejected == token["access_token"]):
                from hashlib import sha256
                account=sha256(json.dumps(str(token["userid"]), separators=(",",":")).encode()).hexdigest()
                token = self._exchange(expected_account=account, grant_type="refresh_token",
                                       refresh_token=token["refresh_token"])
            return token["access_token"]

    def _request(self, path, params):
        access = self.token()
        refreshed = False
        for attempt in range(5):
            self.sleep(.65)
            try:
                response = self.session.post(BASE + path, data=params,
                    headers={"Authorization": "Bearer " + access}, timeout=60,
                    allow_redirects=False)
                status = response.status_code
                if status == 429 or status >= 500:
                    try:
                        delay = float(response.headers.get("Retry-After", 2**attempt))
                    except ValueError:
                        delay = 2**attempt
                    if delay > 60:
                        raise WithingsError("throttled")
                    self.sleep(max(0, delay))
                    continue
                if status == 401:
                    data = {"status": 401}
                elif status != 200:
                    raise WithingsError("http_error")
                else:
                    data = response.json()
            except requests.RequestException:
                self.sleep(2**attempt + random.uniform(0,.25))
                continue
            except ValueError:
                raise WithingsError("invalid_api_response") from None
            if not isinstance(data, dict):
                raise WithingsError("invalid_api_response")
            status = data.get("status")
            if status in AUTH_FAILURE:
                if refreshed:
                    raise WithingsError("reauthorization_required")
                access = self.token(rejected=access)
                refreshed = True
                continue
            if status in PERMISSION:
                raise WithingsError("permission_denied")
            if status in (522, 601):
                self.sleep(2**attempt + random.uniform(0,.25))
                continue
            if status != 0 or not isinstance(data.get("body"), dict):
                raise WithingsError("provider_error")
            return data["body"]
        raise WithingsError("retry_exhausted")

    def pages(self, path, action, **params):
        if (path, action) not in ACTIONS:
            raise WithingsError("unsupported_action")
        seen = set()
        for _ in range(1000):
            body = self._request(path, {"action": action, **params})
            yield body
            if not body.get("more"):
                return
            cursor = body.get("offset")
            if not isinstance(cursor, (str, int)) or str(cursor) in seen:
                raise WithingsError("invalid_pagination")
            seen.add(str(cursor))
            params["offset"] = cursor
        raise WithingsError("pagination_limit")
